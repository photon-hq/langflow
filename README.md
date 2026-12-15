# lfx-photon

Official Langflow extension bundle for [Photon](https://photon.codes) messaging (beta API `2026-07-01`) across iMessage, SMS, WhatsApp, WhatsApp Business, email, and Telegram.

## Requirements

- **Python**: `>=3.11,<3.15` (Python 3.11–3.14)
- **Langflow**: `1.13.x` (`lfx>=1.13.0,<2.0.0`)
- **Photon Python SDK**: `photonhq-api>=0.13.0,<0.14` (installed automatically)

## Installation

Install `lfx-photon` into the Python environment running Langflow:

```bash
pip install lfx-photon
```

Restart Langflow after installation. All 8 components load automatically under the **Photon** bundle in the component sidebar.

You can verify installation with the `lfx` CLI:

```bash
lfx extension list
```

## Configuration

### Credentials and project selection

- **Photon API Key** (`PHOTON_API_KEY`): every API-calling component defaults to the Langflow Credential Variable `PHOTON_API_KEY`. Both **Project API keys** (`pho_sk_...`) and **Account Service Keys** (`pho_ask_...`) are supported.
- **Project** (`PHOTON_PROJECT_ID`):
  - Every project-scoped component (`Send Message`, `Send Attachment`, `Fetch Attachment`, `List Messages`, `List Spaces`, `Toolkit`) defaults to the Langflow **Generic Global Variable** `PHOTON_PROJECT_ID` (`load_from_db=True`; create it as **Generic**, not **Credential**, because Langflow's `StrInput` rejects Credential variables), with server environment variable fallback when enabled. Use the Global Variable selector to switch Generic variables, or click `×` to paste a `pho_prj_...` project ID directly.
  - **Photon: Reply** reads `projectId` directly from `Received Message` (populated by Photon's `2026-07-01` `message.received` event, falling back to `PHOTON_PROJECT_ID` only if a synthetic payload omits it), so it requires only **Photon API Key**.
- **From** and **Space** comboboxes: click the refresh button to populate active project sending lines (`[platform] handle (pho_usr_...)`) and recent conversations (`[platform] kind (pho_spc_...)`). Foreign bots (`managedBy` / missing `resourceId` on Telegram) are excluded automatically. Retired resources are excluded when the API key has `platforms:read`; if the key lacks `platforms:read`, resource-tagged lines are retained without an active-resource check and may include unusable retired lines.

### Staging / custom API base URL

To point Langflow at Photon's staging environment, set the server-side environment variable before starting Langflow:

```bash
export PHOTON_API_URL=https://api.staging.photon.codes
```

`PHOTON_API_URL` defaults to `https://api.photon.codes` and is intentionally never exposed as a canvas input.

## Components (8)

### Agent toolset

| Component | Class | Tool Mode | Summary |
| --- | --- | --- | --- |
| **Photon: Toolkit** | `PhotonToolkitComponent` | Multi-tool (`Actions` panel) | All-in-one Agent toolset exposing 19 Photon tools (6 enabled by default, 13 optional) with a `Default From` line and a hard `Read Only` switch. |

### Standalone flow components

| Component | Class | Tool Mode | Summary |
| --- | --- | --- | --- |
| **Photon: Send Message** | `PhotonSendMessageComponent` | Single-component Tool Mode (`Images` excluded) | Send text (`plain`, `markdown`, or `html`), images, or text + images to an existing `Space` or `From` + `To` (see [Channel notes](#channel-notes)). Supports reply threading, email headers (`Subject`, `To`, `CC`, `BCC`, `Reply-To`), Telegram options (`richMessage`, `sendAs`), and optional `Idempotency Key`. |
| **Photon: Send Attachment** | `PhotonSendAttachmentComponent` | Single-component Tool Mode (`File` excluded) | Upload and send one file or native voice message (`Send as Voice Message`) to a `Space` or `From` + `To`. Supports optional Telegram caption and `sendAs="file"` (omitted for voice). |
| **Photon: Fetch Attachment** | `PhotonFetchAttachmentComponent` | Disabled (flow-only) | Fetch attachment metadata (`Attachment` JSON output with `file_path`) and download the file into Langflow flow storage (`File` Message output for downstream vision or file components). |
| **Photon: List Messages** | `PhotonListMessagesComponent` | Single-component Tool Mode | List messages in a project or `Space` with direction, platform, time-bound, sort, and pagination filters. Auto-resolves `perspectiveUserId` when `Space` is given without `Resource ID`. |
| **Photon: List Spaces** | `PhotonListSpacesComponent` | Single-component Tool Mode | List conversations (`Spaces`) filtered by platform, participant handle/ID, recent message activity, timestamps, and pagination. |

### Inbound webhook bot components

| Component | Class | Tool Mode | Summary |
| --- | --- | --- | --- |
| **Photon: Message Received** | `PhotonMessageReceivedComponent` | Disabled (bot-flow only) | Parses Photon `message.received` payloads from Langflow's built-in `Webhook` component (preserving `projectId` from `data.object` / `data`), filters by platform/content type/text/regex, skips self-sent messages and control records (`message.read`, `typing`, and the legacy `space.typing.update`), sets `session_id = space.id`, and stores deduplicated inbound turns in Langflow session memory. Outputs `Message` (JSON) and `Text` (chat `Message`). |
| **Photon: Reply** | `PhotonReplyComponent` | Disabled (bot-flow only) | Replies in the received message's project (`projectId`) and `Space` using the receiving line (`receivedBy.id`) with deterministic `Idempotency-Key: <inbound_message_id>.reply` (no separate `Project` input needed). Handles both `202` (`Idempotent-Replayed: true`) and `422` (`IDEMPOTENCY_KEY_REUSED`) without duplicate sends or duplicate session memory rows. Empty reply text sends nothing. |

## Photon: Toolkit reference (19 tools)

Connect **Photon: Toolkit** to a Langflow **Agent** node (`Chat Input -> Agent (Photon: Toolkit) -> Chat Output`) and enable **Tool Mode** on the **Photon: Toolkit** node to open Langflow's native **Actions** panel.

### Default enabled tools (6)

| Tool | Kind | Description |
| --- | --- | --- |
| `send_message` | Write | Send a text message (`plain`, `markdown`, `html`) to an existing `space_id`. Optional `parent_message_id`, `sender_id`, email headers, `telegram_rich_message`, and `idempotency_key` for retrying ambiguous failures. |
| `list_messages` | Read | List messages in a project or `space_id`. Excludes `message.read` and `typing` (or legacy `space.typing.update`) control records by default (`include_control_messages=False`). Auto-resolves `perspectiveUserId` when `space_id` is passed without `resource_id`. |
| `get_message` | Read | Fetch a single message by `message_id`, including delivery status and failure details. |
| `list_spaces` | Read | List conversations (`Spaces`) with platform, participant, activity, timestamp, and pagination filters. |
| `create_or_get_user` | Write | Find or create a contact user by `platform` and E.164 phone / email `handle` (unsupported on Telegram). |
| `create_or_get_space` | Write | Find or create a direct or group `Space` on iMessage, SMS, WhatsApp, WhatsApp Business, or email (unsupported on Telegram). Automatically includes the project's sending line when omitted and passes it as `actorId`. Returns `SPACE_CREATION_PENDING` while Photon still creates a new Space (see [Channel notes](#channel-notes)). |

### Optional read tools (8, disabled by default)

Toggle these on individually in the **Actions** panel when needed:

| Tool | Description |
| --- | --- |
| `get_space` | Fetch a `Space` by `space_id`. Set `include_participants=True` to resolve up to 50 participant profiles. |
| `list_users` | List contacts and project sending lines with platform, activity, timestamp, and pagination filters. |
| `get_user` | Fetch a single user by `user_id` (`pho_usr_...`). |
| `list_attachments` | List attachment metadata records (metadata only; does not download files). |
| `get_attachment` | Fetch metadata (`filename`, `contentType`, `sizeBytes`) for one attachment without downloading it. |
| `count_messages` | Count messages matching optional filters, optionally bucketed by `interval="day"` and `time_zone`. |
| `count_spaces` | Count spaces matching optional platform, participant, activity, and time filters. |
| `count_users` | Count users matching optional filters. |

### Optional write tools (5, disabled by default)

| Tool | Description |
| --- | --- |
| `delete_message` | Delete or unsend a message (`message.delete`). Supports optional `scope`, `reason`, and `idempotency_key`. |
| `mark_message_read` | Send a read receipt for an inbound message, as the line that received it: on iMessage Photon marks the whole `Space` read (`markSpaceRead`); elsewhere it sends a `message.read` message replying to it. Supports optional `idempotency_key`. |
| `set_space_typing` | Show (`typing=True`) or hide (`typing=False`) the typing indicator in a `Space` (a `typing` message). |
| `share_contact_profile` | Share the sending line's contact name and avatar profile with a `Space` (a `profile` message). |
| `set_chat_background` | Set a `Space` background to one of Photon's 24 built-in presets (e.g. `skyDusk`, `auroraGreen`, `colorIce`) or clear it (`clear=True` / `preset="none"`) through `updateSpace`. Photon applies it in the background and reports the outcome as `space.updated` / `space.update.failed` webhook events. Supports optional `idempotency_key`. |

`edit_message` was removed in `0.2.0`: Photon API `2026-07-01` (`photonhq-api` `0.13.0`) no longer accepts `message.update` content on `sendMessage` and has no public operation that edits a sent message.

### Read Only mode, Actions panel, and HITL safety

- **Read Only switch**: Turning **Read Only** on removes all 8 write/mutating tools at source—both from the **Actions** panel and from the runtime tool list—leaving only the 11 strictly read-only tools (with `list_messages`, `get_message`, and `list_spaces` enabled by default).
  - **Note on toggling `Read Only`**: Flipping **Read Only** on or off rebuilds `tools_metadata` with the mode's default selection (3 read defaults when ON, 6 defaults when OFF), resetting any custom **Actions** checkboxes you previously toggled.
- **Human-in-the-Loop (HITL) approval**: In interactive Langflow flows (Playground / chat API), you can use Langflow's native tool-approval / HITL controls on write actions such as `send_message` or `delete_message`. Unattended webhook flows do not support HITL prompts and will reject HITL-enabled graphs.
- **No file paths or URLs as LLM tool arguments**: Neither **Photon: Toolkit** nor any single-component Tool Mode schema exposes local file paths or external URLs to the model.
  - `Images` on **Photon: Send Message** and `File` on **Photon: Send Attachment** stay flow-authored (`tool_mode=False`).
  - **Photon: Fetch Attachment** keeps Tool Mode disabled so models cannot trigger arbitrary attachment downloads.
  - `set_chat_background` only accepts Photon's 24 built-in presets or `none`/`clear=True`.
- **Default From**: Configure **Default From** on **Photon: Toolkit** to prefer an active project sending line when the model omits `sender_id`. When creating a Space (`create_or_get_space`) with contact IDs and no sending line, `Default From` (if on the requested platform) is added to the participants. For operations on an existing `Space`, `Default From` is used when it is a participant of that Space (or when `participantIds` is empty/missing); otherwise the operation uses an active agent line that is a participant of that Space. If the Space has no such line, the operation returns an error and does not select a line from the project.

## Inbound webhook bot setup

### Flow wiring

Wire a multi-turn auto-reply bot as follows:

1. **Webhook** (`JSON` / `output_data`) -> **Photon: Message Received** (`Webhook Payload`)
2. **Photon: Message Received** (`Text`) -> **Agent** (`Input`)
3. **Photon: Message Received** (`Message`) -> **Photon: Reply** (`Received Message`)
4. **Agent** (`Response`) -> **Photon: Reply** (`Text`)

For inbound image or attachment processing (e.g. vision), wire **Photon: Message Received** (`Message`) -> extract the attachment ID (`content.attachmentId` for single `attachment` or `voice` messages, or each attachment part's `attachmentId` inside `content.parts[]` for `group` text-and-image messages, fetching each attachment separately) -> **Photon: Fetch Attachment** (`Attachment ID`) -> (`File`) -> vision-capable LLM or **Agent**.

### Photon webhook destination configuration

1. **Run under a dedicated Langflow user**: Create a dedicated Langflow service user that owns only the bot flow and its scoped variables, and generate an API key for that user.
2. **Construct the webhook URL**:
   ```text
   https://<your-langflow-host>/api/v1/webhook/<flow_id>?x-api-key=<LANGFLOW_API_KEY>
   ```
3. **Create a Photon webhook destination**:
   - Pin **`apiVersion`** to **`2026-07-01`**.
   - Subscribe to **`message.received`**.
   - Point the destination URL at your public HTTPS Langflow webhook endpoint above.

### Webhook security and operational limitations

- **Treat the `?x-api-key=` URL as a secret (and ensure webhook auth is enforced)**: Langflow's built-in `Webhook` component passes only the JSON request body into the flow and does not verify Standard Webhooks signatures on `/api/v1/webhook/{flow_id}`. On Langflow `1.13.0` and `1.13.1`, keep `LANGFLOW_WEBHOOK_AUTH_ENABLE=True` (setting it to `False` disables API key verification and allows unauthenticated invocation), or run Langflow `1.13.2+` where webhook API key validation is always required. With webhook auth enabled, protect the destination URL as a bearer secret; if cryptographic signature verification is required, deploy an operator-supplied front gateway / reverse proxy (the pattern documented by Langflow for custom webhook auth) that verifies the raw request body against Photon's Standard Webhooks headers (`webhook-id`, `webhook-timestamp`, and `webhook-signature`) before forwarding to Langflow.
- **Public HTTPS required**: Photon rejects non-HTTPS destination URLs (`422 VALIDATION_FAILED`) and blocks private/loopback addresses on delivery. Local development requires a public HTTPS tunnel (such as `cloudflared`).
- **Early `202 Accepted` return**: Langflow's webhook endpoint immediately responds `202 Accepted` and executes the flow asynchronously in a background task. If the flow fails after acceptance (for example due to an upstream LLM error or invalid Photon key), Photon considers the webhook delivered and will **not** retry it.
- **`403` non-retry on key rotation**: If the Langflow API key in the webhook URL is revoked or invalid, Langflow responds with `403`, which Photon treats as a non-retryable client error. When rotating keys, create the new key and update the Photon webhook destination URL *before* revoking the old key.
- **4-day / 20-attempt destination disablement**: If your Langflow endpoint is unreachable or repeatedly returns retryable errors, Photon retries with exponential backoff and disables the webhook destination after 4 days or 20 failed attempts.
- **Best-effort session memory deduplication**: **Photon: Reply** enforces at-most-once delivery on Photon via `Idempotency-Key: <inbound_message_id>.reply` (handling both identical-body `202` + `Idempotent-Replayed: true` and divergent-body `422 IDEMPOTENCY_KEY_REUSED`). To prevent duplicate conversation history on webhook redeliveries, **Photon: Message Received** and **Photon: Reply** inspect the most recent 50 stored messages in that `Space`'s Langflow session (`session_id = space.id`) before inserting. This memory deduplication is best-effort: redeliveries arriving after more than 50 subsequent messages in the same space, or overlapping concurrent executions, may still store duplicate memory entries even though Photon sends at most one reply.

## Channel notes

- **Telegram**: Photon does not support `create_or_get_user` on Telegram and cannot start new Telegram chats proactively (`OPERATION_UNAVAILABLE`; `create_or_get_space` only resolves an existing 1-on-1 chat after the person has messaged the bot). Wait for the contact to message your Telegram bot first, then send using the existing `Space` ID (from `list_spaces` or `message.received`).
- **New Spaces (`From` + `To` and `create_or_get_space`)**: When Photon must create a new `Space`, it may accept the request and create the `Space` in the background (`202` with no body), so there is no `Space` ID yet. Because Photon caches that `202` response for the same `Idempotency-Key`, replaying the same key will keep returning `202` rather than the created `Space`. **Photon: Send Message** and **Photon: Send Attachment** stop without sending; wait for the `Space` to appear in `list_spaces` (or the `space.created` webhook), then send to that `Space` ID directly. `create_or_get_space` returns `{"status": 202, "code": "SPACE_CREATION_PENDING", "idempotencyKey": ...}`; do not replay the same `idempotency_key`—find the created `Space` with `list_spaces` (or `space.created`).
- **Shared lines**: On shared iMessage/WhatsApp lines, the recipient must message the line first before outbound sends are allowed (`SHARED_LINE_INBOUND_REQUIRED` / `SPACE_NOT_SENDABLE`).
- **`list_messages` query modes**: When querying by `space_id` without `resource_id` (or with `perspective_user_id`), Photon runs in user-perspective mode and does not allow combining `platform`, time bounds (`created_since`, `created_before`, `updated_since`, `updated_before`), or `order_by="updated_at"`. `perspective_user_id` and `resource_id` are mutually exclusive—to combine `space_id` with platform/time filters or `exclude_content_types`, remove `perspective_user_id` and pass `resource_id` instead.

## Development

```bash
uv sync --locked
uv run ruff format --check
uv run ruff check
uv run mypy
uv run lfx extension validate src/lfx_photon --execute-imports
uv run pytest
```

## License

Apache-2.0. See [LICENSE](LICENSE).
