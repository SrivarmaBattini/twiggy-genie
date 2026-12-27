# Twiggy Genie architecture

```mermaid
flowchart TD
  Web[React + TypeScript + Tailwind on Vercel] -->|Bearer + SSE| Chat
  Web -->|Profile, live cart, orders| Rest
  External[External MCP client] -->|Bearer or OAuth| MCP
  subgraph Host[FastAPI on Vercel]
    Chat[Chat controller] <--> GeminiClient[Native function planner]
    Chat --> Client[Official MCP client]
    Client -->|Streamable HTTP over ASGI| MCP[Stateless /mcp]
    MCP --> Services[Commerce and guardrails]
    Rest[REST API] --> Services
    Rest --> Auth[Argon2id and JWT]
    MCP --> Auth
    Chat --> Auth
    Services --> Catalog[Validated catalog in memory]
    Services --> DB[(Supabase PostgreSQL on staging)]
    Auth --> DB
    Services --> Clock[Timestamp simulator]
  end
  GeminiClient <--> Gemini[Gemini API]
  Runner[Evaluation runner] --> Chat
  Runner --> Rest
```

## Catalog and delivery

The loader validates both JSON arrays at import, rejects missing or duplicate records and indexes the original restaurant and dish IDs. Descriptions are dropped before constructing public restaurant records. This removes embedded instructions from the model path. Other tool data remains untrusted. The query engine filters structured values and short name substrings over only 3,000 dishes. Exact price, allergen, time and dietary checks are deterministic. RAG would add unnecessary indexing and could omit an eligible exact match.

The simulated is_open flag alone determines availability, including overnight entries. Operating hours are metadata. The delivery point is a supplied latitude/longitude pair within 70 km of the selected city centre, otherwise the centre below. Address text is a label and is not geocoded.

| City | Latitude | Longitude |
|---|---:|---:|
| Bengaluru | 12.9716 | 77.5946 |
| Mumbai | 19.0760 | 72.8777 |
| Delhi | 28.6139 | 77.2090 |
| Hyderabad | 17.3850 | 78.4867 |
| Chennai | 13.0827 | 80.2707 |
| Pune | 18.5204 | 73.8567 |

Travel minutes equal Haversine distance in km divided by 20 km/h times 60. ETA rounds preparation plus travel up to a whole minute. The cart uses the maximum ETA because one restaurant prepares dishes in parallel. Quantities multiply price. This simulation ignores traffic, real road distance and kitchen load.

## Identity, state and policies

Registration stores a salted Argon2 password hash. Each evaluation identity is fresh and has no login password. Login and evaluation issue signed short-lived bearer credentials. Every protected REST request validates the JWT and the subject's existence. MCP middleware checks the bearer credential on each request and keeps identity scoped to that request. ChatGPT signs in through OAuth with PKCE. Its access tokens are scoped to MCP, and grants are stored in PostgreSQL. The Twiggy browser holds its sign-in token in session storage.

The database stores one active cart per user as a compact dish-ID-to-quantity map alongside the profile, active rules and cart version. Previews and orders reference the user. Orders preserve purchased names, quantities, prices, delivery details and rules in snapshots. Local SQLite uses `BEGIN IMMEDIATE` transactions. Hosted PostgreSQL uses a private schema and locks the account row while executing cart or order operations, so concurrent requests can't consume the same preview twice.

The effective dietary hierarchy from most restrictive is Jain, veg, eggetarian, nonveg. Jain requires both vegetarian type and the Jain flag. Eggetarian allows eggs and veg. The server unions normalized allergens and takes the smaller deadline and budget across active rules and supplied limits. Registered customer budgets apply to the current order. Evaluation accounts still have the hard cap supplied when creating the test token. Searches account for existing cart value, excluding an item being replaced. The full proposed basket is rechecked before saving. Replacing the last item can switch restaurants. Mixing restaurants is rejected. Emptying the cart resets persisted cart rules. A profile edit clears the cart and increments its version. Catalog allergen metadata covers this simulation only.

## Agent and approvals

1. The browser submits the user turn and a signed, user-bound context. The controller checks direct confirmation phrases against pending state before model planning. Chat events carry actual tool starts, results, structured cards, response fragments and signed next-turn context.
2. The official SDK client initializes and discovers the MCP tools. Genie uses the same authenticated endpoint inside the FastAPI app that external clients access over HTTPS. For language planning the model receives recent context, relevant profile preferences, current cart, available non-placement schemas and user text. A typed plan distinguishes discovery, menu lookup, cart edits, order requests, tracking and clarification. Common input constraints are also extracted in code. The controller asks a single question when a target is ambiguous. A direct card action can supply a precise ID without model inference.
3. The controller searches through MCP and restricts selection to returned dish IDs. With multiple candidates the configured model selects via a native function call. Local mode uses the first sorted result. A cart edit followed by preview is automatic for an explicit order request. Tool errors stop that workflow. The browser refreshes the authoritative cart and orders, with seven-second polling while idle.
4. Preview validates the whole cart and stores a random single-use ID with owner, version, complete snapshot, creation and expiry. A new preview supersedes the previous one. Cart changes remove the preview. Profile and price changes also invalidate snapshot equality. The signed chat state carries the reference to the displayed preview. Changing the text or state cannot create a valid backend confirmation.
5. Only the trusted confirmation branch calls place_order. The model has no placement operation or approval argument. For a total above ₹2,000 the first approved call records a fresh challenge. A second user turn returns that challenge to the server. External clients must present the same two prompts when applicable. A preview ID establishes that a preview exists. Neither the ID nor an external client call proves a human saw or approved it.
6. Placement rechecks ownership, expiry, availability, dietary, allergen, budget, ETA, snapshot and extra approval. It inserts the order, clears the basket, increments the version and deletes the consumed confirmation in the same transaction. Concurrent retries cannot consume it twice. Failed transactions roll back.

The simulator derives PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED from elapsed time since creation, one step every 60 seconds by default. Cancellation is allowed through PREPARING and persists as terminal CANCELLED. No background job is needed.

## Evaluation and limits

The runner reads every supplied intent, creates isolated profiles, streams chat through the same API and inspects actual cart and order records. Where completion is expected, the runner sends a separate approval turn after preview and another for high-value challenges. It records trace summaries, returned results, model usage when available, latency and reasons for misses. Stored results exclude bearer tokens and signed chat state.

The first local run matched the single word “biryani” in “chicken biryani for two” and selected mutton. The parser now builds multi-word phrases from catalog names and prefers longer matches. The evaluator checks both the dish and quantity. The resulting 35/40 run includes genuine unavailable outcomes detailed in the README. The high-value path is tested independently with six D0001 items costing ₹2,058.

The planner can still misunderstand free text. Keep mandatory allergies and diet in the authenticated profile. Search preferences can narrow subsequent chat turns. Reloading starts a new conversation while persisted cart limits remain.

## Deployment

Vercel serves the Vite frontend and runs FastAPI for REST, chat streaming, and MCP. Supabase PostgreSQL stores staging accounts, carts, previews, orders, and OAuth grants in a private schema. Local development uses SQLite. Keeping staging state in PostgreSQL lets serverless instances share cart and order data and lets those records survive a redeploy. This adds a hosted database dependency, so its availability matters during judging.
