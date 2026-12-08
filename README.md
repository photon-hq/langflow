# lfx-photon

Langflow extension bundle for [Photon](https://photon.codes) messaging (beta API `2026-07-01`) across iMessage, SMS, WhatsApp, WhatsApp Business, email, and Telegram.

## Installation

Requires Python 3.11–3.14 and Langflow 1.13+ (`lfx>=1.13.0,<2.0.0`).

```bash
pip install lfx-photon
```

Restart Langflow after installation to load the `Photon` bundle in the component sidebar.

## Configuration

- **Photon API Key**: defaults to the Langflow Credential Variable `PHOTON_API_KEY`. Supports both project API keys (`pho_sk_...`) and account service keys (`pho_ask_...`).
- **Project**: select from the dropdown when using an account service key (`pho_ask_...`), paste a project ID (`pho_prj_...`), or leave empty to fall back to the Langflow Global Variable or server environment variable `PHOTON_PROJECT_ID`.
- **Staging API override**: set the server environment variable `PHOTON_API_URL` (for example `https://api.staging.photon.codes`). The base URL is never exposed as a canvas input.

## Core components

- **Photon: Send Message** (`PhotonSendMessageComponent`) — send text or text + images to a `From` + `To` pair or an existing `Space`. Supports single-component Tool Mode (images remain flow-authored only).
- **Photon: Send Attachment** (`PhotonSendAttachmentComponent`) — upload and send a file or voice message to a `From` + `To` pair or an existing `Space`. Supports single-component Tool Mode (file input remains flow-authored only).
- **Photon: Fetch Attachment** (`PhotonFetchAttachmentComponent`) — fetch attachment metadata and download the file to Langflow flow storage for downstream vision or file nodes (Tool Mode disabled).

## License

Apache-2.0. See [LICENSE](LICENSE).
