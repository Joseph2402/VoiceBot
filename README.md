# Relay website assistants

Relay lets an operator connect a business website, index its content, and embed a conversational booking assistant with one script. FastAPI serves the dashboard, public API and zero-dependency Shadow DOM widget. PostgreSQL stores tenant-scoped knowledge, requests and background jobs.

## Run locally

1. Install Python 3.11 or newer. Start PostgreSQL with pgvector 0.8+ and the standard contrib extensions. For a new local database with Docker, run the following command. The volume keeps data across restarts.

   ```sh
   docker run --name relay-db -e POSTGRES_USER=chatbot -e POSTGRES_PASSWORD=chatbot -e POSTGRES_DB=chatbot -p 127.0.0.1:5432:5432 -v relay-data:/var/lib/postgresql/data -d pgvector/pgvector:pg16
   ```

2. From the repository root, apply the initial migration once to the empty database. With Docker, the following commands work on Windows, macOS and Linux.

   ```sh
   docker cp backend/schema.sql relay-db:/tmp/relay-schema.sql
   docker exec relay-db psql -U chatbot -d chatbot -v ON_ERROR_STOP=1 -f /tmp/relay-schema.sql
   ```

   With an existing PostgreSQL instance, run `psql -v ON_ERROR_STOP=1 -d DATABASE_NAME -f backend/schema.sql` using a role allowed to create the extensions. On Supabase, run the migration in the SQL Editor and include the extension schema (typically `extensions`) on the application's search path. Use a direct or session-mode connection. RLS is enabled without public policies. The backend connects as the table owner or a dedicated trusted server role with the necessary table access and RLS bypass. Keep this role private.

3. Create and activate a virtual environment, then install the service.

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r backend/requirements.txt
   Copy-Item backend/.env.example backend/.env
   ```

   On macOS or Linux, use `source .venv/bin/activate` and `cp backend/.env.example backend/.env`.

4. Generate `ENCRYPTION_KEY` and place it in `backend/.env`. Keep the encryption key stable and back it up so saved tenant keys remain readable.

   ```sh
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

   Set `DATABASE_URL` to the PostgreSQL connection string. Set `GEMINI_API_KEY` to a Gemini Developer API key, or supply a key in each assistant's settings. Set `DEV_MODE=true` for pages served on localhost. Set `RELAY_OPERATOR_USER_ID` to the trusted operator account UUID from Supabase Authentication → Users. This account signs in with email and password and can manage **all** assistants and bookings. Tenant keys are encrypted using Fernet and public endpoints never return them.

5. Start the server from the repository root and open the dashboard at [localhost:8000](http://localhost:8000).

   ```sh
   python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
   ```

6. Sign in, select **Create assistant**, enter the canonical website URL and save. Enter exact hostnames for each production embed site, including any required `www` hostname. Leaving this field empty enables the website hostname. Select **Crawl website** and wait for the indexed chunk count. The Supabase access token stays in page memory and refreshing locks the dashboard.

7. Select **Copy script**, paste it before the closing body tag on the host website, and open the launcher. Test a known product or service, then submit a booking request and refresh **Booking requests**. A localhost API URL works only on your own computer. Use the public HTTPS dashboard to copy the production embed.

## Model settings

`CHAT_MODEL` defaults to `gemini-3.5-flash-lite`, Google’s replacement for `gemini-2.5-flash`. Model eligibility and routing depend on the Gemini project. Set this to a Flash model available to your project that supports `streamGenerateContent` and function calling. Google retired `text-embedding-004` in January 2026. Relay uses `gemini-embedding-001` with retrieval task types and a 768-dimensional output. If you change `EMBEDDING_MODEL`, choose a model supporting the same batch API and fields, restart every replica and re-ingest every bot. Relay checks the stored model identifier before retrieval. [Google model lifecycle](https://ai.google.dev/gemini-api/docs/deprecations)

## Ingestion and booking behavior

- The crawler probes the public Shopify product feed and cart currency, reads JSON-LD offers, follows nested XML sitemaps and falls back to same-origin links. Variant records retain published price, SKU, availability and URL. Missing fields stay unknown. The crawler reads server-rendered HTML. Client-rendered catalogs need accessible structured data or a product feed.
- `PAGE_LIMIT` defaults to 50 HTML pages and up to 50 feed products per crawl. Limits also apply to sitemap files, response size, crawl duration and total chunks. Use a canonical website URL after any cross-host redirect. The network client checks resolved addresses and follows bounded same-host redirects on page fetches. Webhooks use the exact configured destination.
- Embeddings are batched. A transaction replaces the old index only after the new index succeeds. Background workers claim database jobs with row locks. An interrupted transaction rolls back and its queued job is available after restart.
- The assistant retrieves up to six chunks filtered by bot ID. It collects contact information and the preferred time, asks for confirmation and records a request. The business confirms actual availability. A unique fingerprint deduplicates identical requests in the same bot and session.
- Booking creation and webhook enqueue share a transaction. The worker posts the booking JSON, including its ID and contact fields, to the configured URL. Receivers must deduplicate using the booking ID or the `Idempotency-Key` header. A 2xx response marks delivery. Failed deliveries retry up to eight times with exponential backoff starting at 30 seconds. The dashboard displays delivery status. An operator can requeue a failed job after correcting its destination by updating that job's `url`, resetting `attempts` to zero and setting `due_at=now()`.
- Widget history and session IDs persist in the embedding origin's local storage, scoped by API URL and bot. History can include personal information supplied by visitors. Clearing the site's storage clears the local conversation. Booking records persist on the server.

## HTTP interface

Run the offline regression suite from the repository root with `python -m unittest discover -s tests -v`. It covers Shopify variants and currency, nested sitemap discovery, JSON-LD offers, chunk overlap, domain defaults and private destination rejection.

| Method and path | Purpose |
| --- | --- |
| GET / | Operator dashboard |
| GET /healthz | Database readiness |
| GET, POST /api/bots | List or create assistants |
| GET, PUT, DELETE /api/bots/{id} | Read, replace settings, or permanently delete a bot and its records |
| POST /api/bots/{id}/ingest | Queue a crawl and return HTTP 202 |
| GET /api/bots/{id}/bookings?offset=0 | Read 50 bookings, newest first |
| GET /api/widget/config/{id} | Public branding on an allowed origin |
| POST /api/widget/chat | Stream JSON SSE frames with text, done or error |
| GET /widget.js | Browser embed script |

Admin calls require `Authorization: Bearer <SUPABASE_ACCESS_TOKEN>`. A settings PUT takes the complete configuration. Omit `api_key` to keep the saved tenant key and send null to remove it. Public widget calls require the browser Origin or Referer. Domain checks control browser embedding. A caller outside a browser can supply these headers. The database-backed chat budget defaults to 60 requests per bot per minute and is configurable with `CHAT_PER_MINUTE`.

## Deploy

1. Provision persistent PostgreSQL, enable backups, apply the migration, and set a TLS-enabled connection string using your database provider's certificate settings.
2. Deploy the repository to a long-running Python service. Install the requirements, set secrets through the host's secret manager and run `python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000`. Use your host's assigned port where required. Keep at least one replica running for background processing. Each Uvicorn worker opens a pool of up to 12 database connections.
3. Terminate HTTPS at the reverse proxy. Disable proxy buffering and compression for `/api/widget/chat`, allow streaming requests for at least 125 seconds, and configure a request-body limit (e.g. 1 MiB) and per-client rate limits. Route all paths to FastAPI. Use `/healthz` for readiness.
4. Keep `DEV_MODE=false`, restrict the operator dashboard and admin API to authorized staff, and allow outbound HTTPS to Gemini, tenant sites and webhook receivers. Use HTTPS webhook URLs for customer data. Configure your booking retention policy and server-side backups.
5. On sites with a Content Security Policy, allow the service origin in `script-src` and `connect-src`. The widget injects a Shadow DOM stylesheet and host styles. Verify compatibility with any policy that restricts inline styles. Use a publicly reachable HTTPS service origin for the embed.
6. Before release, crawl a representative production website, verify a sourced answer using the deployed Gemini key, submit a test booking, and confirm receipt at your webhook destination. Review failed crawls, webhook status and Gemini quota during operation.

## Email accounts and live voice

For an existing database, run backend/migrations/002_bot_owner.sql before deploying this version. In Render set SUPABASE_URL to the project's HTTPS API URL and SUPABASE_PUBLISHABLE_KEY to its publishable key. Enable the Email provider and Allow new users to sign up in Supabase Auth. Set the Auth Site URL to the public Relay dashboard and configure SMTP for delivery to your users. Visitors select Create account, then confirm their email if confirmation is enabled. With confirmation disabled, signup immediately opens their workspace. Users sign in with their own email and password and manage assistants they create. Existing assistants remain operator-managed. The operator can assign an existing bot by updating bots.owner_id to the intended Supabase Auth user's UUID. Use Lock workspace to end the local dashboard session and sign in again when the access token expires.

The widget's Voice button requests microphone access on HTTPS. Allow the Relay WebSocket origin in the storefront's connect-src policy. The backend streams microphone audio to Gemini Live using the bot's Gemini key and plays the spoken response. Set LIVE_MODEL to an audio-capable Live model enabled for your project. Sessions last up to five minutes, with eight concurrent sessions per worker. Voice uses up to twelve indexed excerpts and directs booking requests to text chat.

## Preview and paid installation

Apply backend/migrations/003_widget_features.sql to an existing database before deploying. The migration preserves installation access for existing bots. New bots start with installation locked. Customers can use Test chatbot in Relay Console before paying. After confirming payment outside Relay, sign in with the configured operator’s email and password and select Unlock after payment on the paid bot. The server enforces the lock for storefront chat and voice. Console previews use a bot-specific pass that expires after 30 minutes.

Upload a PNG, JPEG, WebP or GIF logo up to 250 KB in Edit settings. Re-crawl existing product catalogs to collect image URLs. Product cards appear for indexed products referenced in the assistant's reply. Spoken conversations display the transcript inside the widget.

## Crawl permission and policies

Apply backend/migrations/004_crawl_permission.sql to an existing database before deploying. The console requires users to confirm permission for the displayed URL each time they queue a crawl. API clients must send JSON with authorized set to true and website_url set to the bot's current URL. Pending jobs created before the migration need to be queued again.

Privacy and terms pages are available at /privacy and /terms. Review them against your actual operating practices and add your business identity, privacy contact and retention details before publishing them to customers.

## Inbox, website diagnostics and live appointments

Apply backend/migrations/005_inbox_calendar.sql before deploying to an existing database. The console shows text conversations, handoff requests, replies, reported unanswered questions and bookings. Visitors can use Ask a person and receive the team's replies while the widget is open. Results count activity captured after enabling this feature. Configure a retention process for stored conversations.

Confirm crawl permission and choose Refresh daily to queue a crawl every 24 hours while the worker is running. A changed URL needs fresh permission. Indexed pages lists source URLs and product chunks with missing image URLs.

Add openings in the Appointment calendar using your browser's local time. The text bot can offer available slots, then reserve the chosen slot after the visitor confirms and provides contact details. The reservation is atomic and sends the existing booking webhook when configured. Requests without a selected slot still go to staff for confirmation. The calendar is hosted in Relay and uses one appointment per opening. Voice directs visitors to text for bookings.

## Google Calendar

Apply backend/migrations/006_google_calendar.sql first. Enable the Google Calendar API in Google Cloud, create a service account and download its JSON key. In Google Calendar share the intended calendar with that service account's email and give it Make changes to events access. Under Integrate calendar copy its Calendar ID.

In Relay Edit settings, enter that Calendar ID, set the appointment length and upload the service account JSON. Use a dedicated service account with access limited to the calendars for this assistant. The key is encrypted at rest. Clear the Calendar ID to disconnect the assistant.

The assistant offers openings from the Relay calendar. When a visitor confirms one, Relay checks Google for conflicts and creates an event before confirming the reservation. The event contains the service and appointment time. Contact details remain in Relay. Google Calendar changes made outside Relay do not import new openings or cancel Relay bookings. Use the Conversation inbox to reply to handoffs in the widget.

## Search without Gemini embedding quota

Apply backend/migrations/007_postgres_search.sql before deploying to an existing database. PostgreSQL full-text search is the default. It indexes crawled text and retrieves relevant passages without calling Gemini embeddings. Previously indexed pages can be searched immediately. Gemini still generates chat replies. Set SEARCH_MODE=gemini and re-crawl to opt into vector embeddings again.
