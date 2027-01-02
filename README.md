# mcp

One self-hosted [MCP](https://modelcontextprotocol.io) connector that gives Claude your
[InvenTree](https://inventree.org) inventory and the [DigiKey](https://www.digikey.com) catalogue.

```
Claude ──HTTPS──> mcp ──> inventree_*  (eiaro/inventree-mcp, run inside)
                   │ └──> digikey_*    (DigiKey API)
                   └ checks a token from your OpenID Connect provider
```

Each tool names its service, for example `inventree_search_parts` ("InvenTree: Search parts") and
`digikey_search_parts` ("DigiKey: Search parts"). A service is on when its variables are set, and one
service failing does not stop the other.

| Service | What Claude can do |
|---|---|
| InvenTree | Read parts, stock, orders, builds and more. With `INVENTREE_WRITE_ENABLED=true` also change them, in two steps: plan, then apply. |
| DigiKey | Search parts, see stock, price breaks, parameters and substitutes. With `DIGIKEY_ACCOUNT_ID` also read your orders. It cannot order. |

This is for your own use: everyone in `ALLOWED_SUBJECTS` shares the same InvenTree token and DigiKey app.

## Set up

You need Docker, a public HTTPS address, and an OpenID Connect provider that can issue JWT access
tokens for a given API (`aud`) with a scope. The steps use [Pocket ID](https://pocket-id.org) 3.

1. **Provider.** Create an API whose resource is your `PUBLIC_URL`, with the permission `mcp:use`.
   Create a confidential client with the callback `https://claude.ai/api/mcp/auth_callback` and allow
   it that permission on behalf of people. Your user ID goes into `ALLOWED_SUBJECTS`.
2. **InvenTree.** Create a user for Claude with only the roles it should have, and a token for it.
   The address must be `https://`.
3. **DigiKey.** Create a production app at [developer.digikey.com](https://developer.digikey.com) with
   Product Information V4, and Order Status if you want your orders. Leave Ordering off.
4. **Start it.**
   ```sh
   cp .env.example .env   # fill it in
   docker compose --profile tunnel up -d --build
   ```
   The tunnel profile needs a Cloudflare Tunnel token and a DNS route for your host name. Without the
   profile, point your own HTTPS proxy at `127.0.0.1:8000`.
5. **Claude.** Add a custom connector with your `PUBLIC_URL`, and the client ID and secret from step 1.
   With writing on, keep `inventree_apply_write_plan` and `inventree_apply_structure_plan` on "ask".

## Claude Code

A connector added in Claude also shows up in Claude Code when both use the same account. Otherwise run
the server locally, with no public address or sign-in. Only the InvenTree and DigiKey parts of `.env` are
needed:

```sh
claude mcp add --scope user parts -- \
  uv run --frozen --directory ~/mcp --env-file ~/mcp/.env mcp-gateway --stdio
```

Replace `~/mcp` with the folder of this repository.

## Good to know

- **InvenTree version:** works with InvenTree API 570 (InvenTree 1.7.4) and newer, and was checked with
  570 and 614 (InvenTree 1.8.0 and 1.8.1). inventree-mcp 1.0.0 itself only allows 570;
  `src/mcp_gateway/inventree_child.py` lifts that, so a later InvenTree could break some tools.
- **InvenTree 1.8:** stock, build and sales order actions such as stock_add or build_issue need the
  "change" role, where 1.7 asked for "add". Stock in a location with "Exclude from Stock" set is not
  counted as in stock.
- **DigiKey limits:** a standard app gets 1000 product calls a day. Each tool makes one call, and part
  data is cached for 10 minutes. Read DigiKey's
  [API agreement](https://developer.digikey.com/api-user-agreement) before you copy its data elsewhere.
- **Secrets:** they stay in `.env` on your server and are never sent to Claude.

## Develop

```sh
uv sync
uv run pytest
DIGIKEY_CLIENT_ID=… DIGIKEY_CLIENT_SECRET=… uv run mcp-gateway --stdio   # no sign-in
```

To add a service, write a module with a `build()` that returns a `FastMCP` server, and list it in
`SERVICES` in `src/mcp_gateway/server.py`.

MIT licensed. inventree-mcp is a separate MIT-licensed project by Ronny Eia.
