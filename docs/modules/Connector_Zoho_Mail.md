# Zoho Mail connector

Branch: `Connector_Zoho_Mail`

A signed-in account links its Zoho mailbox, then reads mail and, after an explicit confirmation, sends mail from the `/mail` window.

## Files
- `backend/zmail.py`: connector logic (connect, tokens, folders, messages, draft, send)
- `backend/app.py`: routes `GET /api/mail/overview`, `POST /api/mail/connect`, `GET /api/mail/callback`, `POST /api/mail/disconnect`, `GET /api/mail/folders`, `GET /api/mail/messages`, `GET /api/mail/message`, `POST /api/mail/draft`, `POST /api/mail/send`
- `frontend/src/components/MailPanel.jsx`: the mail window
- `backend/mcp_tools.py`, `backend/mcp_server.py`: read-only MCP tools `mail_status`, `mail_list_folders`, `mail_search`, `mail_read`
- Tests: `backend/tests/test_zmail.py`, `backend/tests/test_mcp_mail.py`

## Settings (`backend/.env`)
- `ZOHO_CLIENT_ID`, `ZOHO_CLIENT_SECRET`
- `ZOHO_ACCOUNTS_URL` (the data centre of your Zoho app, default `https://accounts.zoho.in`)
- `ZOHO_REDIRECT_URI` (default `http://localhost:8000/api/mail/callback`), `FRONTEND_URL`
- `DRIVE_TOKEN_KEY` (shared vault key that encrypts the tokens)
- `MCP_MAIL_OWNER` (account used by the MCP mail tools)

## Safety
- Scopes: read accounts, folders and messages, and create (send) messages. Nothing is deleted, moved or marked.
- Refresh tokens are stored encrypted, one row per account (table `mail_tokens`).
- The OAuth `state` is signed and marked as mail, so a callback cannot be forged or attached to another account.
- Mail HTML is converted to plain text on the server before it reaches the browser.
- Sending takes two steps: `draft` returns exactly what would go out plus a signed confirmation tied to the account and the exact text; `send` needs it. It works once, lasts 10 minutes and breaks if one letter changes.
- Limits: 10 sent mails per hour per account, 20 recipients, capped subject and body size.

## Notes
- Only Zoho's own data-centre accounts servers are ever called with a token or secret.
- The MCP mail tools are read-only; sending exists only in the web app.
- The Zoho app must be created in the API console of the user's own data centre.
