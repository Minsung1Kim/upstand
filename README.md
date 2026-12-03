# Upstand

Upstand is a team standup, sprint and retrospective app with a React client, Flask API, Firebase Authentication and Firestore.

## Run locally

1. Create a Python virtual environment and install the backend dependencies with `python -m pip install -r server/requirements.txt`.
2. Copy `server/.env.example` to `server/.env`. Set `FIREBASE_SERVICE_ACCOUNT_KEY` to a service account file path or its JSON contents. Set a random `SECRET_KEY` and use `http://localhost:3000` for `ALLOWED_ORIGINS`. OpenAI is optional.
3. Copy `client/.env.example` to `client/.env.local` and enter the web app configuration from the same Firebase project. Enable the sign-in providers used by the app.
4. Run `python start_server.py` from the project root. In a second terminal run `npm ci --prefix client`, then `npm start`.

Run `npm run build` for the production frontend and `python -m unittest discover -s server -v` for the backend workflow checks. These tests mock Firestore and Firebase identity.

## Existing workspaces

The company selector also discovers older company IDs through the signed-in user's team membership in Firestore. Creating new teams or redeeming invitations requires a server-backed company record. Browser-only company codes cannot establish ownership. Reconcile any legacy workspace with its administrator before enabling new invitations for it.

## Access, retention and AI

Company members can join teams in that company. Team members can submit standups, work on tasks and resolve blockers. Team owners and managers can plan, start, edit, archive and complete sprints or delete tasks. Only owners can change an existing member's role. Team and sprint deletion archives the parent record under its original ID in `archived_teams` or `archived_sprints`. Child records stay stored for recovery. There is no automatic purge. An administrator can restore the parent to its original collection after reviewing access and confirming that the ID is free.

The default configuration keeps team text inside the app. To enable external analysis, configure `ENABLE_TEAM_AI=true`, `OPENAI_API_KEY` and `OPENAI_MODEL` on the server after agreeing the data handling with the team. Team summaries send standup text and blocker analysis sends the blocker description. New activity records store the actor, workspace, team, action and timestamp. Older analytics records retain their existing fields.

## Reconciling historical data

An administrator can supply a JSON manifest with a `companies` array of objects containing `id`, `name` and a verified `owner_uid`, and a `duplicates` array of objects containing reviewed blocker document IDs `keep` and `duplicate`. Either array may be omitted. Review browser-only ownership outside the application. Confirm the original team, author and text for duplicate blockers and review any resolution history before choosing the keeper.

Run `python server/reconcile.py --project PROJECT_ID MANIFEST.json` to preview. Add `--apply` to commit reviewed mappings. Each mapping is transactional and can be retried. Archived duplicates retain their original data and keeper ID.

## Emulator integration tests

Use a disposable Firebase project ID of `demo-upstand`. Start the Auth and Firestore emulators with the Firebase CLI using `firebase emulators:start --project demo-upstand --only auth,firestore`. In another shell, set `GCLOUD_PROJECT=demo-upstand`, `FIREBASE_AUTH_EMULATOR_HOST=127.0.0.1:9099` and `FIRESTORE_EMULATOR_HOST=127.0.0.1:8080`, then run `python -m unittest discover -s server -v`. Adjust ports to match the CLI output. The integration test creates disposable users and records. The client supports `REACT_APP_AUTH_EMULATOR_URL` for a loopback emulator and a demo project ID.
