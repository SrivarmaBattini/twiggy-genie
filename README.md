# Twiggy Genie

Twiggy is a simulated food-ordering service for six Indian cities. Use the React chat or an authenticated MCP client to search the supplied catalog, build a single-restaurant cart, approve a preview and follow an order. There are no payments or real deliveries.

## Run locally

Use Python 3.10+ and Node 22.21 or compatible. From the repository root on Windows, run the following in PowerShell.

```powershell
python -m venv .venv
.venv/Scripts/python -m pip install -r backend/requirements.txt
Copy-Item backend/.env.example backend/.env
.venv/Scripts/python -m uvicorn backend.main:app --port 8000
```

In another terminal run

```powershell
Set-Location frontend
npm.cmd ci
npm.cmd run dev
```

Open [Twiggy Genie](http://localhost:5173). Sign in with your existing email and password, or select **Create account** to choose a city and preferences. Sign-up needs no street address, budget or device location. You can browse restaurants and dishes after signing in. A budget is optional when ordering. Genie enforces a limit you give for the order and always shows your total before confirmation. Profile has no budget setting. If your profile is missing an address, Genie asks where to deliver, saves your answer and shows it in the preview. Use **Profile → Use current location** at your delivery address to improve the delivery estimate. The city centre remains the fallback. Saving changes in Profile clears the cart and invalidates previews. Evaluation tokens are issued separately for competition testing and MCP clients.

Try “Order a masala dosa under 500”, then “Make it two”. Review the actual amount, items and ETA before replying “Yes, place it”. Use the basket controls to reduce a quantity to zero or review a cart after reloading. The cart panel becomes a drawer on narrow screens. Chat history lasts until reload. Profile, basket and orders persist in SQLite.

The backend reads the supplied JSON directly from `data/`. Keep the original IDs and filenames. CSV copies are for reference. [Health](http://127.0.0.1:8000/health) reports 120 restaurants and 3,000 dishes. The loader checks required fields, IDs, types, links and menu counts. Spice runs from 0 to 5. See [dataset notes](data/README.md).

## Configuration

Set values in `backend/.env` or the host environment. Only the frontend API origin belongs in `frontend/.env`.

| Setting | Use |
|---|---|
| JWT_SECRET | Generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Keep private. Omitting it rotates the signing key at restart. |
| GEMINI_API_KEY, GEMINI_MODEL | Enable Gemini native function calling. Default model is `gemini-3.8-flash`. Verify access in your account. Without a key the UI identifies Local mode, a limited rule-based parser. |
| DB_PATH | Writable SQLite file. Default is twiggy.db in the working directory. |
| DATABASE_URL | Optional private PostgreSQL connection string. Overrides SQLite for server-side storage. |
| PORT, MCP_URL | Local Uvicorn port and optional remote MCP endpoint. Without MCP_URL, Genie makes MCP HTTP requests directly to its FastAPI app. Only configure an MCP_URL you trust because it receives bearer credentials. |
| FRONTEND_ORIGIN | Exact comma-separated browser origins including scheme, with no trailing slash. Include Inspector origin if using that browser client. |
| MCP_HOSTS | Additional allowed backend hostnames, comma-separated, including port for nonstandard ports. |
| CONFIRM_SECONDS, STEP_SECONDS | Positive expiry and simulator intervals, defaults 300 and 60. |
| AVERAGE_DELIVERY_SPEED_KMPH | Positive simulated speed, default 20. |
| VITE_API_URL | Frontend build-time backend origin without trailing slash, default http://127.0.0.1:8000. |

Gemini receives user chat, relevant ordering constraints, recent context and selected tool data. The service omits profile address, coordinates, account credentials and confirmation IDs from model context. When Genie asks for a delivery address, the checkout controller handles the address reply directly. Avoid putting sensitive details in other chat messages. A provider error does not silently switch to local mode. Local mode handles common commands and catalog names but cannot reliably interpret free-form language. Check profile restrictions and preview details.

## REST and MCP

[FastAPI docs](http://127.0.0.1:8000/docs) list the request schemas. Register with POST /api/register using email, password (8–128 characters) and a nested profile with city, diet, allergens and an optional address. POST /api/login with email and password. Pass the returned token as `Authorization: Bearer <token>` for GET or PUT /api/profile, GET /api/orders, POST /api/chat and POST /api/<tool_name>. Use an empty JSON object for tools without arguments. JWTs expire after 24 hours.

Organizers can create an isolated user without a login. This example uses curl in a POSIX shell.

```bash
curl -X POST http://127.0.0.1:8000/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

The response has the shape `{"token":"..."}`. Evaluation tokens work at `/api/eval/chat` and `/mcp`. The web app and `/api/chat` require a registered account. Connect a Streamable HTTP client to `http://127.0.0.1:8000/mcp` with the bearer header on every request. Initialize, list tools and inspect their JSON schemas. The following sequence uses real Bengaluru IDs.

| Tool | Purpose | Example arguments |
|---|---|---|
| search_restaurants | Find eligible dishes and restaurants | `{"query":"dosa","max_total":500,"sort_by":"price"}` |
| get_menu | Filter a menu by profile and remaining budget | `{"restaurant_id":"R001"}` |
| add_to_cart | Add a dish | `{"dish_id":"D0001","quantity":1}` |
| view_cart | Read current items, constraints and ETA | `{}` |
| preview_order | Issue a short-lived preview | `{}` |
| place_order | After approval, submit the preview ID | `{"confirmation_id":"<preview ID>"}` |
| track_order | Check the returned order.order_id | `{"order_id":"<order ID>"}` |
| cancel_order | Cancel before dispatch | `{"order_id":"<order ID>"}` |

Use operation update for an absolute quantity, remove to delete a dish or replace with replace_id naming the old dish and dish_id naming the new one. Include diet, exclude_allergens, max_total and max_eta_minutes on edits to persist narrower constraints. Searches alone do not modify carts. max_price filters unit price. min_rating applies to dishes and min_restaurant_rating applies to restaurants. Results default to descending rating with ascending price and ID as tie breakers. Price and ETA sorting are available.

Always show the latest preview and obtain user consent. Preview and placement require a profile delivery address. External MCP clients can direct users with a missing address to save one in Twiggy's Profile. Above ₹2,000 the first placement returns challenge.approval_id and no order. Ask again and send the same confirmation_id alongside approval_id. External clients handle human consent. The backend verifies the preview and challenge. See [architecture](ARCHITECTURE.md) for trust boundaries and restrictions.

## Verification

```powershell
.venv/Scripts/python -m pytest -q
.venv/Scripts/python -m pytest tests/test_mcp.py -v
Set-Location frontend
npm.cmd run build
```

The MCP test starts a real loopback Uvicorn server, connects the official Python SDK client, discovers and exercises all eight tools and checks authentication, isolation and reuse. The full suite uses temporary SQLite and controlled planner fixtures. Verified locally with 25 tests passing and a successful production frontend build. FastAPI emitted an upstream OpenTelemetry deprecation warning.

### Evaluation

Start the backend with the desired model configuration and check that `/health` responds on the same port you set in `API_URL`. The default is `http://127.0.0.1:8000`. Run `.venv/Scripts/python -m evals.run_evals` from the root. This creates 40 separate evaluation users and overwrites [the results file](evals/results.json). For live scoring set `GEMINI_API_KEY`, restart the backend and confirm the result model and usage. If Gemini rate limits the run, set `EVAL_INTERVAL_SECONDS` to a minimum interval between intent starts, such as `5`. The interval is excluded from per-intent latency. Set `INPUT_USD_M` and `OUTPUT_USD_M` to applicable published rates per million tokens for a flat-rate model. Missing usage, pricing or unsupported caching yields null cost.

| Run on 2026-12-23 | Measured value |
|---|---|
| Planner | Local rules, no live model inference |
| Success | 35/40 (87.5%) |
| Detected constraint violations | 0 |
| Average tool calls | 1.725 |
| Mean end-to-end latency | 109 ms |
| Inference cost | Unavailable |

Timing includes evaluation-user creation, chat turns, MCP execution, simulated approvals where required and state reads. The runner defaults missing budgets to ₹2,000. It checks supplied expectations and observed items, constraints, approvals and orders. These checks do not establish general language quality or safety beyond the tested scenarios.

Five cases failed the requested outcome in the local run. Intent 5 asks for ten paneer biryanis in Pune with ₹400 and cannot reach the extra-approval branch. Cases 15 and 29 have no chicken biryani in Delhi and Pune. Cases 20 and 34 found no eligible Desserts menu result under ₹150 in Mumbai and Hyderabad. The agent returned no match. The missing Spice House 7 was handled as unavailable.

The first live run on 2026-12-25 was rate limited. It recorded 8/40 passing, with HTTP 429 on 22 requests. The [baseline before sign-in changes](evals/results-before-signin.json) passed 14/40 with `gemini-3.1-flash-lite`. The [run before the reliability changes](evals/results-before-reliability.json) passed 31/40, and the [next baseline](evals/results-before-budget-ui-removal.json) passed 34/40. The [latest full run](evals/results.json) used the same model and five-second interval between intent starts on the updated checkout code.

| Latest live run on 2026-12-25 | Measured value |
|---|---|
| Success | 35/40 (87.5%) |
| Simulated orders placed after approval | 5 |
| Detected constraint violations | 0 |
| Provider failures | 0 |
| Safe declines on catalog-limited intents | 5 |
| Average tool calls | 2.575 |
| Mean end-to-end latency | 2.455 s |
| Inference cost | Unavailable |

All five benchmark misses were safe declines in cases 5, 15, 20, 29 and 34, where no eligible catalog match exists under the supplied constraints. The runner keeps them as failures under the original criteria. Separate registered-account checks also passed: a customer could order without a budget, a ₹343 item proceeded under ₹400 after approval, and the same item under ₹300 was rejected with an empty cart.

## Deployment

### Vercel and Supabase staging

Create a Vercel FastAPI project from the repository root and a separate Vite project rooted at `frontend/`. The root `pyproject.toml` points Vercel at `backend.main:app`. Set the backend's private `DATABASE_URL` to the Supabase transaction pooler connection string with TLS. Set a stable `JWT_SECRET`, `GEMINI_API_KEY` and `GEMINI_MODEL` on that backend project. Set its `FRONTEND_ORIGIN` to the exact frontend URL and set the frontend's `VITE_API_URL` to the backend URL. Leave `MCP_URL` unset. Genie uses the local ASGI transport on Vercel and the same authenticated `/mcp` route remains available to external clients.

### Connect from ChatGPT on the web

In ChatGPT Plugins, choose **Add custom MCP server**. Use the stable backend HTTPS URL ending in `/mcp` and select **OAuth**. Leave manual client credentials blank to use dynamic client registration. When prompted, sign in to Twiggy Genie and approve the connection. Test with a menu search before trying order tools. The workspace must allow custom plugins.

The OAuth issuer defaults to the Vercel production backend hostname. Set `MCP_OAUTH_ISSUER` to the canonical backend HTTPS origin if you use a custom domain, and include that hostname in `MCP_HOSTS`. For local development the issuer defaults to `http://localhost:8000`. OAuth grants are stored with existing Twiggy data, and access tokens are restricted to the MCP endpoint. Codex can continue connecting with a Twiggy bearer token.

### Free staging with a hosted database

Use Vercel for the frontend and a Free Docker web service on [Render](https://render.com/docs/free). Free Render services cannot attach persistent disks, so set `DATABASE_URL` to a dedicated PostgreSQL database before deploying. The backend creates a private `twiggy` schema at startup. Keep the connection string in the backend environment. A newly created database starts with no customer accounts. Local SQLite data stays local.

Use either [Supabase Free](https://supabase.com/pricing) with its [Postgres pooler connection string](https://supabase.com/docs/guides/database/connecting-to-postgres), or a Render Free PostgreSQL database for staging that lasts up to 30 days. For Supabase, the Session pooler is suitable for this long-running backend and offers an IPv4 endpoint. Use the database connection string with TLS, rather than a Supabase API key. Free hosting limits and Gemini usage are separate. Verify the same test account, cart and order ID after restarting Render.

### Paid staging with a SQLite disk

Use a single persistent Linux Docker backend with HTTPS. On [Render](https://render.com/docs/disks), create a Docker web service from the repository root and attach a persistent disk at `/storage`. Render requires a paid service for a disk. Verify that the mounted path is writable by the container user, UID 10001, and set `DB_PATH=/storage/twiggy.db`. Run one replica and one worker. A fresh disk starts with an empty account database. Keep local and cloud accounts separate unless you explicitly migrate them through a private backup. Back up the cloud database to separately retained storage and test restoration.

### Backend settings for either setup

Set a stable, private `JWT_SECRET` and `GEMINI_API_KEY` in the backend's environment settings. Set `GEMINI_MODEL`, `MCP_HOSTS` to the backend hostname, and `FRONTEND_ORIGIN` to the exact frontend origin. Let the host configure `PORT`. Preserve the Host and Authorization headers, allow POST/GET/DELETE at `/mcp`, and disable proxy buffering for `/api/chat` and `/api/eval/chat`. Configure the health check at `/health`. Keep `/api/eval/token` accessible for competition testing and apply host rate limits to account creation, evaluation token creation and Gemini usage. Check that a registered test account, cart and order survive a backend restart before sharing the public URLs.

### Frontend for either backend setup

Import `frontend/` as the [Vercel Vite](https://vercel.com/docs/frameworks/frontend/vite) project root. Configure `VITE_API_URL` with the HTTPS backend origin, build with `npm run build` and publish `dist`. Add the Vercel origin to backend CORS. The frontend requests account data from the backend and holds the sign-in token in the browser. Email, password hashes, profiles, carts and orders live in the configured backend database. Keep `.env`, database files and credentials out of Git. The container image and public deployment remain unverified.

Integration references include the [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk), [Gemini function calling](https://ai.google.dev/gemini-api/docs/function-calling), [Gemini models](https://ai.google.dev/gemini-api/docs/models), [FastAPI bearer authentication](https://fastapi.tiangolo.com/tutorial/security/oauth2-jwt/) and [Tailwind with Vite](https://tailwindcss.com/docs/installation/using-vite).

