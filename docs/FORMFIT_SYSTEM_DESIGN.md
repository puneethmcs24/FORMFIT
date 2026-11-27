# FormFit System Design and Requirements

## 1. Purpose and Scope

FormFit is a cross-platform fitness application for exercise planning, workout and nutrition logging, camera-based form feedback, recovery tracking, progress analytics, and coaching. This document describes the current implementation and gives proposed operational requirements where the repository does not define or measure them.

The system provides fitness guidance and tracking; it is not a medical device and does not replace professional medical or coaching advice. Form analysis and food nutrition values are estimates.

## 2. High-Level Design

### 2.1 Architecture

![FormFit high-level design](formfit-hld.svg)

For the detailed component architecture and end-to-end user flows, see the [detailed design and project flow diagram](formfit-detailed-design-flow.svg).

### 2.2 Main Components

| Component | Responsibility |
| --- | --- |
| Expo client | Authentication state, navigation, profile, exercise library, workout/nutrition/recovery logging, coaching and analytics screens. Built with React Native and Expo Router for iOS, Android and web. |
| Pose page | Runs in a mobile WebView or web iframe. Uses camera video and MediaPipe Pose to estimate 33 body landmarks, calculate selected joint angles, evaluate exercise rules, draw feedback, count reps and report a session summary. |
| FastAPI service | REST API, input validation, JWT authentication, account-scoped reads/writes, fitness and nutrition calculations, AI service calls and pose-page hosting. |
| MongoDB | Stores user profiles and fitness records. Records are associated with a user ID and queried through authenticated API handlers. |
| External services | Anthropic API powers food image estimates and, when configured, coach responses. Managed OAuth session exchange supports Google sign-in. MediaPipe JavaScript assets are loaded from a CDN. |

### 2.3 System Boundaries and Key Decisions

- Camera frames and per-frame pose processing stay on the client; the API stores form-check summaries and workout records, not a video stream.
- Food image analysis and AI coach responses require network access and a configured service key. The coach has a local fallback; food scanning returns a low-confidence editable fallback if the vision request fails.
- Exercise definitions and split templates are seeded in backend code. Form analysis has rules for squat, push-up, deadlift, bench press, pull-up, overhead press, lunge and plank patterns; several library exercises map to one of these patterns.
- Workout, nutrition, form and recovery data are persisted in MongoDB. Analytics and scores are calculated by the API from stored profile and activity data.

## 3. Detailed Design

### 3.1 Client Design

1. The Expo Router entry point loads the root layout and authentication provider.
2. The authentication provider restores the stored token and calls `GET /api/auth/me`. A failed or expired token is cleared and the user is returned to authentication.
3. The authenticated home shell presents Home, Workouts, Nutrition, Coach and Profile. Additional screens provide form check, exercise details, fitness score, recovery, analytics, achievements and post-workout summaries.
4. The API client adds the stored bearer token to JSON requests and surfaces API errors to screens.
5. The form-check screen opens the backend-hosted pose page inside a WebView on mobile or iframe on web. Camera permission is required. The pose page sends ready, rep and end events to the client. On completion, the client stores form-check results and a workout record.
6. The nutrition flow can submit a base64 meal photo for analysis. The returned estimate is editable before `POST /api/nutrition/log-food` writes it to the user's daily log.

### 3.2 Backend Design

- FastAPI routes are mounted under `/api`.
- Pydantic request models validate user input for profiles, workouts, nutrition, recovery, chat and related operations.
- Protected endpoints use a bearer JWT. The token contains a user ID and expires after 30 days. Database filters for user records use that ID.
- Passwords are hashed with bcrypt. Google sign-in exchanges a managed OAuth session ID server-side before issuing a FormFit JWT.
- MongoDB access is asynchronous through Motor. The API owns persistence; clients do not connect directly to the database.
- Fitness score, nutrition targets, recovery recommendation, analytics and achievements are calculated or assembled by backend logic from the user's records.
- External AI requests use a bounded timeout. Failures are handled with fallback responses for coach and food scan flows.

### 3.3 Data Design

Collections observed in the implementation:

| Collection | Main data |
| --- | --- |
| `users` | Account identity, password hash or OAuth profile, measurements, goal, split and streak. |
| `workouts` | User ID, timestamp, split/day, exercises, duration, calories and notes. |
| `nutrition` | User ID, date, meals/macros and water amount. |
| `form_checks` | User ID, timestamp, exercise ID, per-rep scores, average score and issues. |
| `recovery` | User ID, date, soreness, sleep and energy values. |
| `coach_msgs` | User ID, coach session ID, role, message content and timestamp. |
| `user_schedule` | User-specific cached schedule entries; cleared when a split is changed. |

Application-generated IDs are used for records. User-linked records must remain isolated by `user_id`. Database indexes for user/date and user/timestamp access patterns should be established and verified before production scale.

### 3.4 API Surface

All paths below are prefixed with `/api`.

| Area | Main operations |
| --- | --- |
| Authentication/profile | `POST /auth/signup`, `POST /auth/login`, `POST /auth/google-session`, `GET /auth/me`, `PUT /profile` |
| Exercises/plans | `GET /exercises`, `GET /exercises/{exercise_id}`, `GET /splits/{split}`, `POST /splits/select` |
| Workouts/form | `POST /workouts`, `GET /workouts`, `POST /form-check`, `GET /form-check/history` |
| Nutrition | `POST /nutrition`, `GET /nutrition/today`, `POST /nutrition/scan`, `POST /nutrition/log-food`, `POST /nutrition/delete-meal`, `GET /nutrition/targets`, `PUT /nutrition/goal`, `PUT /nutrition/targets` |
| Recovery/progress | `POST /recovery`, `GET /recovery/latest`, `GET /fitness-score`, `GET /analytics/heatmap`, `GET /analytics/muscle-activation`, `GET /analytics/plateau`, `GET /achievements` |
| Coach/pose | `POST /coach/chat`, `GET /coach/history/{session_id}`, `GET /pose-view` |

### 3.5 Core Workflows

**Exercise form check**

1. User selects an exercise and grants camera access.
2. The pose page loads MediaPipe assets, detects body landmarks and applies the selected exercise rule on each usable frame.
3. It displays the skeleton, form warnings, rep count and form score. The client can end the set.
4. The client posts the form summary and a corresponding workout record. The result is displayed in the post-workout flow.

**Food photo logging**

1. User captures or selects a meal photo.
2. Client posts the image as base64 to the authenticated scan endpoint.
3. Backend sends the image to the vision API and parses the estimated meal and macros. On failure it returns an editable fallback marked low confidence.
4. User confirms or edits the values. The client posts the confirmed values for persistence and refreshes daily totals.

**Coach conversation**

1. Client sends a session ID and message to the authenticated chat endpoint.
2. Backend gathers user context and recent activity, then calls the configured language model or the local coach fallback.
3. User and assistant messages are stored under the authenticated user's ID and session ID; response is returned to the client.

## 4. Functional Requirements

| ID | Requirement |
| --- | --- |
| FR-01 | The system shall allow a user to register with email/password, sign in, sign out, restore an existing session and sign in through the supported Google OAuth flow. |
| FR-02 | The system shall allow an authenticated user to view and update profile measurements, fitness goal and training split. |
| FR-03 | The system shall provide an exercise library with exercise details, cues, equipment and filtering/search. |
| FR-04 | The system shall provide supported workout split templates and allow a user to select a split. |
| FR-05 | The system shall allow a user to record workouts and retrieve their workout history. |
| FR-06 | The system shall provide camera-based form feedback for the supported exercise patterns, including landmark visualization, rep count, form score and detected cues. |
| FR-07 | The system shall save completed form-check summaries and provide form-check history. |
| FR-08 | The system shall allow users to record meals, macros and water intake, view daily totals, remove a meal and manage nutrition targets. |
| FR-09 | The system shall support meal-photo analysis, allow the user to review/edit estimated values, and persist the confirmed entry. |
| FR-10 | The system shall calculate nutrition targets from profile, goal and recent activity when sufficient profile data is available, and allow target overrides. |
| FR-11 | The system shall allow a user to log sleep, soreness and energy, view the latest recovery entry and receive a readiness recommendation. |
| FR-12 | The system shall provide fitness score, training analytics and achievement views based on available user profile and activity history. |
| FR-13 | The system shall provide an AI coach conversation using user context, retain conversation history and provide a fallback response if the external model is unavailable. |
| FR-14 | The system shall restrict private profile and activity data to the authenticated owner. |
| FR-15 | The system shall communicate loading, permission, service-unavailable and fallback states without silently treating estimates as verified facts. |

## 5. Non-Functional Requirements

The figures below are proposed targets for a small production pilot; they are not current benchmark results.

| ID | Requirement |
| --- | --- |
| NFR-01 Availability | Target at least 99.5% monthly availability for the API, excluding announced maintenance and third-party outages. |
| NFR-02 Performance | Target p95 under 2 seconds for ordinary API operations under the agreed pilot load, excluding external AI calls. AI requests should have a bounded timeout and clear fallback/error state. |
| NFR-03 Form responsiveness | Target at least 15 usable pose-analysis frames per second on supported recent mobile devices. Verify on representative low-, mid- and high-tier devices; performance depends on camera, browser/WebView and CDN access. |
| NFR-04 Security | Use HTTPS in deployed environments, store secrets outside source control, replace development JWT defaults, restrict production CORS origins, validate authorization on every private operation and protect against credential disclosure. |
| NFR-05 Privacy | Explain camera and photo processing before use. Do not retain camera video by default. Disclose that food photos and coach prompts may be sent to third-party AI services. Define deletion, retention and backup policies before release. |
| NFR-06 Data integrity | Validate inputs, associate every private record with an owner, use stable identifiers, and back up MongoDB with a tested restore procedure. |
| NFR-07 Reliability | The client shall handle network loss and AI service failures gracefully; uncertain nutrition estimates must remain reviewable and editable. |
| NFR-08 Compatibility | Support current platform versions compatible with the selected Expo SDK and modern browsers/WebViews that support camera access and WebRTC, subject to camera permissions. |
| NFR-09 Usability/accessibility | Keep primary logging flows usable on phone-sized screens, provide clear permission/error states and avoid relying on color alone for form warnings. |
| NFR-10 Maintainability | Keep API schemas, exercise rules and platform configuration documented; pin and audit runtime dependencies; include automated API and core-flow tests in release validation. |
| NFR-11 Scalability | Scale API instances independently from managed MongoDB. Establish tested limits for request size, concurrency, database connections and AI-provider rate limits before increasing user load. |

## 6. Hardware Requirements

### 6.1 End-User Device

| Use | Minimum / recommended baseline |
| --- | --- |
| Mobile app | A recent iOS or Android phone supported by the selected Expo SDK; camera, microphone/browser media permission capability, at least 4 GB RAM recommended for smooth pose processing. |
| Form check | Rear or front camera capable of 720p video recommended; stable support/placement that keeps the user's body in frame. Good lighting and an unobstructed view improve landmark detection. |
| Web app | Recent laptop/desktop or tablet with a webcam, a modern camera-capable browser and sufficient CPU for real-time MediaPipe inference. |
| Connectivity | Internet access for account/data sync, OAuth, CDN model loading and external AI features. A stable broadband/mobile connection is recommended; the form pipeline still needs network access to load its hosted page and model assets. |

### 6.2 Pilot Server Baseline

- API service: 2 vCPU, 4 GB RAM and 20 GB persistent/log capacity is a reasonable starting point for a low-volume pilot, subject to load testing.
- Database: managed MongoDB or equivalent with backups enabled, TLS and storage sized for expected user records and retention. The application stores summaries and logs rather than video, so media storage is not required by the current flow.
- GPU: not required by the current architecture because pose inference runs on client devices and AI inference is provided by external services.
- Production sizing must be revised using concurrent-user, API latency, database, and AI-provider measurements. These values are recommendations, not tested limits.

## 7. Software Requirements

### 7.1 Runtime and Services

| Layer | Requirement / current project version |
| --- | --- |
| Client | React Native 0.81.5, React 19.1.0, Expo SDK 54.0.35, Expo Router 6.0.24; TypeScript 5.9.3. |
| Client tooling | Node.js version compatible with Expo SDK 54; Yarn 1.22.22 is declared as the package manager. |
| Backend | Python 3 runtime, FastAPI 0.110.1 and Uvicorn 0.25.0. The repository does not pin a Python minor version; deployment should select and test a supported version compatible with the locked dependencies. |
| Database | MongoDB reachable by the backend using `MONGO_URL`; database name configured with `DB_NAME`. |
| Pose | MediaPipe Pose and Camera Utils JavaScript assets loaded from jsDelivr; camera access through browser/WebView APIs. |
| AI | Anthropic API credential configured as `EMERGENT_LLM_KEY` for food scanning and hosted coach responses. Coach has a local fallback; food scan fallback uses editable default estimates. |
| OAuth | Managed OAuth session service configured for Google sign-in and the application's registered redirect origins. |
| Configuration | `MONGO_URL`, `DB_NAME`, `JWT_SECRET`, optional `EMERGENT_LLM_KEY`, and client `EXPO_PUBLIC_BACKEND_URL`. Use deployment secrets, not committed `.env` files. |

### 7.2 Development / Deployment Notes

- Install frontend dependencies with the repository's Yarn package manager; run the Expo development server using the frontend scripts.
- Install backend dependencies from `backend/requirements.txt` and run the ASGI app as `server:app`.
- The backend imports `httpx` for OAuth and Anthropic requests, but `httpx` is not explicitly listed in `backend/requirements.txt`; add and pin it in deployment dependency management before relying on a clean backend install.
- `JWT_SECRET` currently has a development fallback in code. Production deployment must provide a strong secret and must not rely on that fallback.
- Production CORS should allow only the deployed client origins. The current backend configuration allows all origins and is suitable only for development/testing unless deliberately reviewed.
- Validate mobile camera permissions, web camera permissions, CDN availability, AI-provider credentials, MongoDB connectivity and the Google OAuth redirect flow in the target deployment.

## 8. Assumptions and Acceptance Checks

- Hardware sizing and performance/availability figures in this document are starting targets requiring measurement, not guarantees.
- AI-produced nutrition information is an estimate and must be confirmed by the user. Form scores are heuristic feedback based on 2D landmark geometry, not clinical or biomechanical diagnosis.
- Release acceptance should verify signup/login, owner-only data access, a workout log, all nutrition entry paths, each supported form pattern on target devices, AI failure fallbacks, recovery logging, and restore from a database backup.
- Confirm the legal/privacy basis, data retention and third-party AI disclosures for each launch region before release.