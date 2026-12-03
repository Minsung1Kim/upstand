# Deploying Upstand

Build the frontend with Node 22.12 or newer. From the repository root run `npm ci --prefix client` and `npm run build`. Host `client/build` and serve `index.html` for application routes. Set the Vercel root directory to `client`. Vercel settings are in `client/vercel.json`. Supply the Firebase web configuration and public API and socket URLs at build time using the names in `client/.env.example`.

The Dockerfile and Render configuration run Gunicorn with one threaded worker. Run one backend instance so room membership and immediate socket revocation share the same process. Set the Firebase service-account credentials, a persistent random `SECRET_KEY`, and the frontend's HTTPS origin in `ALLOWED_ORIGINS`. The host supplies `PORT`. Build the backend with Python 3.12. The readiness endpoint at `/api/health` reads Firestore with a short timeout and returns 503 when unavailable.

Deploy the repository's Firestore indexes and rules to the intended Firebase project and wait for indexes to finish building before sending traffic. Direct database access from browser clients is denied. Register the frontend hostname with Firebase Authentication. Verify sign-in, team switching, a standup with blockers, sprint completion, and socket revocation in staging. Optional external AI and historical data reconciliation are described in the README.
