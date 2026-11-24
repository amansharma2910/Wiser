**PRODUCT REQUIREMENTS DOCUMENT (PRD)**

*Wiser: an always-on learning agent for short topics. A standalone personal project by Aman Sharma.*

# **1\. Overview**

| Field | Description |
| :---- | :---- |
| **Product Name** | Wiser |
| **Purpose** | A personal agent that turns one short topic into a planned course and keeps the learner on track over Telegram. |
| **Primary Objective** | Help a single learner finish a short self-directed course (two weeks by default), with a measurable rise in understanding. |

The user gives Wiser a concept to learn. Wiser is built for short topics, not long-running courses: the default course length is two weeks, and the agent warns the user at setup if it estimates more than three weeks. The agent plans the course (timeline, topics, material, read list, and quizzes), checks in at times it picks from the user’s Google Calendar availability, tracks what the user has learned, and holds the user accountable with escalating nudges. Each week it proposes a revised plan for the user to approve.

The system follows the always-on agent pattern: the agent sleeps most of the time and wakes for short runs when a message arrives or a timer fires. Five building blocks surround the agent loop: an event inbox, timers, memory, permissions, and an outbox.

**Out of scope for version 1:** multiple users, more than one course at a time, payments, long-running subjects, a native mobile app, and any component from TheAgentic library. This is a standalone implementation.

# **2\. Target Users**

1. **Initial adopter:** Aman Sharma, as the only user. The agent talks to one allowlisted Telegram user.

2. **Target ICP:** not applicable in version 1\. This is a personal tool, not a product for a market.

3. **Scalable end-user base:** not in scope. No multi-user data model or sign-up flow is required.

# **3\. Problem Statement**

Self-directed learning usually stalls for reasons that have little to do with motivation on day one. The learner lacks a plan, cannot trust the material, does not practise recall, and faces no consequence for stopping.

**Core Problems:**

* **No plan:** the learner does not know what to study, in what order, or for how long.

* **Unreliable material:** reading lists produced from a model’s memory can be weak, outdated, or invented.

* **Wasted reading time:** the learner only finds out a source is underwhelming after reading it.

* **No retention loop:** reading without recall practice is forgotten within days.

* **No accountability:** nothing happens when the learner skips a day, so one skipped day becomes a week.

* **Static plans go stale:** a plan written on day one ignores the learner’s real pace and gaps.

**Proposed Solutions:**

| Problem | Solution |
| :---- | :---- |
| No plan | The agent generates a syllabus with a timeline, topics, and a read list. The user approves it before the course starts. |
| Unreliable material | Material comes from live web search (Exa, with Octen as fallback). Every link is fetched and verified before it reaches the user. |
| Wasted reading time | On request, the agent reads a suggested source first, grades its relevance and quality, and summarises its core ideas. Weak sources are replaced with better ones. |
| No retention loop | Each session includes quizzes in four formats, and each topic gets review timers at growing intervals (spaced repetition). |
| No accountability | Missed check-ins trigger nudges that escalate in firmness, within limits the user has agreed to. |
| Static plans go stale | A weekly re-plan is generated automatically from quiz results and attendance, then sent to the user for approval. |

# **4\. Product Goals and Success Criteria**

## **Primary Goals**

* **Goal 1:** the user completes a full course on a chosen concept.

* **Goal 2:** the user’s understanding improves over the course, as shown by quiz results.

* **Goal 3:** daily effort stays small, so the habit survives a busy week.

## **Success Metrics**

The two agreed measures are course completion and quiz score trend. The targets were lowered from the original proposals (80% completion, a 15 point rise) on 17 November 2026 for the first course (section 11.1, decision 5), and are revisited once one course has run.

| Metric | Target | Measurement Method |
| :---- | :---- | :---- |
| Course completion | At least 70% of planned sessions completed by the approved end date. The approved end date is that of the latest approved plan: an approved weekly re-plan can move it, by at most 3 days in total from the first approval (ADR 0019), and the first approval’s figures are reported alongside. Days the course spends paused by the spend ceiling extend the end date; learner pauses and automatic pauses for missed days do not | Session records in Postgres, shown on the dashboard |
| Quiz score trend | A positive trend from week one to the final study week in the average quiz score | Graded quiz results per topic and per week |

# **5\. Core Functional Requirements**

## **5.1 Input and Ingestion**

* **Course setup:** the concept, current level, goal, and minutes per day, collected in a short Telegram conversation. Course length defaults to two weeks.

* **Google Calendar availability:** free and busy times, read to decide when the agent can check in.

* **Dashboard settings:** quiet hours and other preferences, set by the user on the dashboard.

* **Telegram text messages:** answers, questions, approvals, and commands such as pause or resume.

* **Verification requests:** the user asks Wiser on Telegram to verify a source from the read list.

* **Telegram voice messages:** spoken quiz answers, transcribed with ElevenLabs speech to text.

* **Timer events:** check-ins, topic reviews, nudges, and the weekly re-plan.

All inputs are written to one event inbox (a Postgres table) before the agent sees them. Messages that arrive in quick succession are processed together as one batch.

## **5.2 Validation Logic**

* Each inbound message is deduplicated by its provider message ID, so a repeated webhook is never processed twice.

* Only messages from the allowlisted number are accepted. All others are logged and dropped.

* A link reaches the read list only after it has been fetched successfully and its content checked for relevance to the topic.

* Quiz questions on a reading are written from the fetched content of that reading, not from the model’s memory.

* Learner facts (misconceptions, preferences, explanations that worked) are written to Postgres before anything else, and Postgres is their record. mem0 receives each finished fact as a search index and is only ever called with `infer: false`, so no model call happens outside the OpenRouter ledger (ADR 0013).

* A voice note with a low-confidence transcript prompts a request to repeat or type the answer.

* Every outbound message is checked against quiet hours and the active nudge limits before it is sent. One exception (ADR 0014, 21 November 2026): a reply to the learner's own message, queued within 15 minutes of that message's arrival, may be sent inside quiet hours. Check-ins, nudges and anything else Wiser starts are never exempt.

* A syllabus or re-plan takes effect only after the user approves it.

* At setup, if the agent estimates the course at more than three weeks, it warns the user and offers to narrow the topic or split it into shorter courses.

* A source is graded only on its fetched and parsed content. If the page cannot be fetched or parsed, the agent says so and does not guess a score.

* Alternative sources are added to the read list only after the user confirms them.

* A check-in is scheduled only in a slot that is free on the calendar and outside quiet hours.

## **5.3 Core Processing Engine**

* **Agent loop:** a single worker claims pending events, runs the LangGraph agent with the relevant context, writes outputs to the outbox, sets any follow-up timers, and marks the events done. One run executes at a time.

* **Course planning:** the agent researches the concept, sizes the course (two weeks by default), drafts a syllabus with timeline, topics, and read list, and waits for approval. The run ends while waiting and resumes when the approval arrives (a deferred action).

* **Material verification (on request):** when the user asks, the agent fetches and parses the source, analyses it against the course plan and the user’s requirements (goal, level, and time available), and returns a relevance grade, a quality grade, and a short summary of the core ideas.

* **Low-scoring sources:** if the score falls below a set threshold, the agent tells the user the source is not worth their time and suggests alternative reading that covers the same topics. Alternatives pass the same link checks as any other material.

* **Read list update:** once the user confirms the alternatives, they are added to the read list, and the course plan is updated if the change affects it. The agent tells the user what changed.

* **Check-in scheduling:** for each session the agent reads the user’s Google Calendar, picks a free slot outside quiet hours, and sets a timer. One course runs at a time.

* **Sessions:** a short lesson or reading, followed by a small set of questions that mixes formats. A session stays open until the learner completes or skips it; while one is open the next check-in is held and the schedule slides (decided 21 November 2026, see docs/plans/ for the session-engine plan). The learner can end a live course early with `/endcourse`, which takes effect only after a confirmation reply.

* **Quiz formats:** multiple choice, explain it back in free text, applied problems, and voice note answers.

* **Grading:** multiple choice is graded by rule. Free text, applied, and voice answers are graded by the model against a rubric and the source material, with feedback returned to the user.

* **Spaced repetition:** each topic has a review timer. The interval grows after a correct answer and shrinks after a wrong one.

* **Weekly re-plan:** generated automatically each week from results and attendance, then sent for approval. Until approved, the current plan continues and the agent sends one reminder. A default two-week course has one re-plan, at the end of week one. A re-plan re-paces the remaining topics and brings weak topics back into review; it never adds, drops or reorders topics or runs new research (ADR 0019). The weekly summary is sent in the same message.

* **Accountability:** by default, up to three nudges per missed session with rising firmness, none during quiet hours, and the course pauses after three missed days. Because sessions stay open until answered, a session counts as missed when it is not started by the end of the local day its check-in was first delivered; it is flagged, and it stays open. Nudges and the pause count days without progress on the open session, so a session started and left partway through the quiz is nudged the same way; the `missed` flag keeps its definition (ADR 0018, 24 November 2026). After an automatic pause, `/resume` re-sends the waiting step and Wiser proposes a re-plan.

* **Modular nudge policy:** the cadence lives in a separate policy module driven by configuration. Each nudge is logged with its policy ID, so alternative cadences can be A/B tested later without changing the agent.

* **Memory:** markdown files on the VPS hold the instructions, the course plan, progress, and a log of what has been reported. Learner facts (misconceptions, preferences, and which explanations worked) are held in Postgres, which is their record, and indexed in hosted mem0 for semantic recall (ADR 0013). Facts are extracted by Wiser's own model calls through OpenRouter, never by mem0. If mem0 is unavailable, recall falls back to a topic lookup in Postgres. If mem0 requires the account's own model key after its 30 day free period, the rule decided on 21 November 2026 is to supply one rather than drop mem0.

* **Model gateway:** all model calls pass through OpenRouter, with Claude as the default model. The model for each task is set in configuration and can be switched without code changes.

## **5.4 Output Artifacts**

| Output | Format | Description |
| :---- | :---- | :---- |
| Syllabus and timeline | Telegram message, dashboard | Topics, schedule, and read list, sent for approval |
| Session | Telegram message | Lesson or reading with quiz questions |
| Quiz feedback | Telegram message | Score, correction, and a short explanation |
| Source verification report | Telegram message | Relevance grade, quality grade, and a summary of the core ideas. For a low score, a recommendation to skip and suggested alternatives |
| Nudge | Telegram message | Reminder sent under the active nudge policy |
| Weekly summary | Telegram message | Sessions completed, score trend, weak topics |
| Weekly re-plan | Telegram message | Proposed changes to the plan, awaiting approval |
| Dashboard | Web page (Next.js) | Detailed view: mastery per topic, score trend, session history, read list status, upcoming timers, nudge log, and source grades. Also holds settings, including quiet hours and the calendar connection |

# **6\. Integrations and Connectivity**

## **6.1 External Systems**

| System | Purpose | Integration Type |
| :---- | :---- | :---- |
| Telegram Bot API | Send and receive text and voice messages | REST API, with both long polling and webhooks |
| Exa | Primary web search and deep research for course material | REST API |
| Octen | Fallback web search and content extraction when Exa fails or returns nothing | REST API |
| mem0 (hosted) | Semantic search index over learner facts held in Postgres, called with `infer: false` only (ADR 0013) | REST API, hand-rolled client |
| OpenRouter | Model gateway for planning, lesson writing, quiz generation, and grading. Claude is the default model | REST API |
| ElevenLabs | Speech to text for voice note answers | REST API |
| Google Calendar, through Composio | Free and busy times for choosing check-in slots | Composio REST API with its managed Google app and default `calendar` and `calendar.events` scopes; Wiser calls only the free and busy query (ADR 0023) |
| Supabase Auth | Dashboard login by email OTP, with a one-time Telegram account link | Client SDK in the dashboard; the backend verifies tokens against Supabase's JWKS (ADR 0022) |

**Note on the Telegram Bot API.** A bot is created through BotFather from an existing personal Telegram account. Three consequences follow, and all three are improvements on the WhatsApp route this replaced:

* **The bot needs no phone number of its own.** There is no second account, no SIM, and nothing to procure. This removed the single largest external dependency on Phase 1.

* **There is no session to drop.** Bot tokens do not expire and there is no QR link to re-establish. The operational concern becomes webhook delivery health, which is narrower and directly observable through `getWebhookInfo`.

* **This is the platform's sanctioned mechanism**, so there is no account-restriction risk of the kind that applied to automating a personal WhatsApp account. Channel access still sits behind an adapter, so WhatsApp can be added later as an additional channel rather than as an escape route.

One constraint: a bot cannot initiate a conversation until the user has messaged it at least once. For a single-user tool this is a one-time `/start`.

One genuine regression against the WhatsApp route, recorded because it changes a requirement: **the Bot API provides no method for a bot to read back its own sent messages.** An ambiguous send, where the request was dispatched but the response was lost, is therefore unresolvable. The policy is to prefer redelivery over silent loss. See ADR 0005.

## **6.2 Workflow Compatibility**

* **Telegram:** the user learns inside a messaging app they already use daily. See section 11.3 on why this principle weakened when the channel changed.

* **Google Calendar:** check-ins fit around the user’s existing schedule, with no window to maintain by hand.

* **Web browser:** the dashboard opens in any browser for the detailed view and settings.

## **6.3 Architecture Overview**

The diagram shows the components and how they interact. The same diagram is supplied as a Mermaid file for editing.

![][image1]

# **7\. Security, Compliance and Governance**

## **7.1 Data Protection**

* **Encryption:** HTTPS for the dashboard and webhook endpoint through a reverse proxy. Disk encryption on the VPS where the host supports it.

* **Access control:** one allowlisted Telegram user ID, which is numeric and stable. The dashboard uses Supabase email OTP, and the Telegram account is linked once after onboarding. Google Calendar is connected through Composio, which holds the grant; Wiser stores only a connection reference and no Google token (ADR 0023). Postgres is not exposed to the internet.

* **Secrets:** API keys live in environment configuration and never appear in memory files, prompts, or logs.

* **Data handling:** the data is personal learning history of low sensitivity. Message content passes through Telegram, OpenRouter and the model providers behind it, ElevenLabs, and hosted mem0. ElevenLabs keeps voice audio and transcripts by default on non-Enterprise plans; Wiser itself never stores audio (ADR 0021). Analytics event metadata, never message content, passes through PostHog Cloud. Calendar free and busy times are read through Composio, whose grant covers calendar events as well and which logs call payloads, including those free and busy times, for up to a year on its free plan (ADR 0023). Wiser never requests or stores event details. Both retention positions were accepted by the user on 25 November 2026.

* **Untrusted content:** fetched web pages are treated as data, not instructions. The agent’s only actions are messaging the user and writing its own state, which limits the effect of a malicious page.

* **Backups:** daily backup of Postgres and the memory files.

## **7.2 Auditability**

* Every run is logged with the events processed, the model used, token usage, cost, and messages produced.

* Every nudge is logged with its policy ID and whether the user responded.

* Changes to the agent’s notes are reviewable as dated, marker-keyed entries in the append-only log of the course file, and through the daily backups. **Recorded deviation (ADR 0013, 21 November 2026):** the memory files are not kept in git, so individual edits are not diffable commits.

* Approvals for the syllabus and each re-plan are recorded with a timestamp.

* Each source verification is logged with its grades, the outcome, and any read list change that followed.

## **7.3 Regulatory Constraints**

| Area | Requirement | Approach |
| :---- | :---- | :---- |
| Messaging platform terms | **No longer a concern as of ADR 0005.** The Telegram Bot API is the platform's official, sanctioned mechanism for automated agents. The earlier WhatsApp route risked account restriction because it automated a personal account outside Meta's business API |
| Copyright | Source material must not be reproduced at length | Link to sources and write original summaries and questions |
| Privacy law | No specific obligation for a single-user personal tool | Revisit if the tool is ever opened to other users |

# **8\. Acceptance Criteria**

## **8.1 Definition of Done**

* The user can start a course by sending a concept on Telegram and completing the setup questions.

* The agent returns a syllabus with timeline, topics, and a verified read list, and waits for approval.

* If the estimated course length exceeds three weeks at setup, the agent warns the user before planning.

* Check-ins arrive in free slots on the user’s Google Calendar and never during quiet hours.

* The user can sign in to the dashboard with email OTP, link their Telegram account once, and set quiet hours and other settings there.

* The user can ask Wiser to verify a read list source and receives a relevance grade, a quality grade, and a summary of its core ideas.

* For a low-scoring source, Wiser advises skipping it and suggests alternatives for the same topics. Confirmed alternatives are added to the read list, and the course plan is updated if required.

* All four quiz formats work end to end, including voice note answers.

* Topic reviews are scheduled and rescheduled according to quiz results.

* Missed sessions trigger escalating nudges under the default policy, and the course pauses after three missed days.

* The nudge policy can be swapped by configuration, and each nudge is logged with its policy ID.

* A weekly re-plan is generated automatically and applied only after approval.

* A weekly summary is sent on Telegram, and the dashboard shows detailed progress.

* Search falls back to Octen when Exa fails.

* The model for any task can be changed in configuration, through OpenRouter, without code changes.

* The system recovers from a restart with no lost or duplicated events.

## **8.2 Quality Assurance**

| Benchmark | Target | Verification Method |
| :---- | :---- | :---- |
| Link validity | 100% of read list links resolve when sent | Automated check before each send |
| Event handling | No lost or duplicated events | Replay duplicate webhooks and restart the worker mid-run |
| Timer accuracy | Timers fire within 5 minutes of the due time | Compare due time and fire time in logs |
| Quiet hours | Zero non-exempt messages sent during quiet hours (the ADR 0014 reply exemption excepted) | Outbox log review |
| Source grading quality | At least 85% agreement with the user’s own judgment on whether a source was worth reading | Spot check of 10 verified sources |
| Grading quality | At least 85% agreement with the user’s own judgment | Spot check of 20 graded free text answers |

# **9\. Implementation Details**

## **9.1 Third-Party Services and Open-Source Components**

No component from TheAgentic library is used. The project relies on the following external services and open-source tools.

| Component | Type | Usage in This Project |
| :---- | :---- | :---- |
| LangGraph | Open-source framework | Runs the agent loop and its tools |
| Telegram Bot API | Hosted API | Messaging channel, free |
| Exa | Hosted API | Primary search and deep research |
| Octen | Hosted API | Fallback search and extraction |
| mem0 | Hosted service | Semantic memory of learner facts |
| OpenRouter | Hosted API | Model gateway, with Claude as the default model |
| ElevenLabs | Hosted API | Speech to text for voice notes |
| Composio | Hosted service | Google Calendar connection and free and busy queries for check-in scheduling (ADR 0023) |
| Supabase Auth | Hosted service | Email OTP login for the dashboard (section 11.1, decision 2) |
| FastAPI | Open-source framework | Backend: webhook receiver and dashboard API |
| Next.js | Open-source framework | Dashboard front end |
| Postgres | Open-source database | Event inbox, timers, outbox, and course data |
| Docker Compose | Open-source tooling | Runs all services on a single VPS |

## **9.2 Custom Development Required**

| Component | Description | Complexity |
| :---- | :---- | :---- |
| Event inbox and webhook receiver | Durable intake with deduplication and batching | Medium |
| Timer service and scheduler | Check-ins, topic reviews, nudges, weekly re-plan | Medium |
| Calendar-aware slot picker | Reads Google Calendar availability and quiet hours to choose check-in times | Medium |
| Agent worker | LangGraph graph, context assembly, single-run lock | Medium |
| Course planner | Syllabus, timeline, read list, course length check, weekly re-plan with approval | Medium |
| Material researcher | Search adapter with Exa and Octen, link verification | Medium |
| Material verifier | On-request parsing and grading of a source for relevance and quality, core idea summary, alternative suggestions, read list and plan update | Medium |
| Quiz engine and grader | Four formats, rubric grading, spaced repetition | High |
| Nudge policy module | Configurable cadence with policy ID logging | Low |
| Memory layer | Markdown files, a Postgres learner facts table, and hosted mem0 as a recall index | Medium |
| Model gateway | OpenRouter client with per-task model configuration | Low |
| Voice transcription | ElevenLabs speech to text integration for voice notes | Low |
| Outbox and channel adapter | Queued sending, quiet hours check, Telegram adapter with both transports | Low |
| Dashboard | Next.js front end for progress and settings, with its backend logic in the FastAPI app and Supabase email OTP auth | Medium |

**Technical Considerations:**

* One worker and one run at a time keeps memory files free of write conflicts.

* **Revised 20 November 2026 by ADR 0010.** Course state is split across two stores, and each is authoritative for what it holds. Postgres is the point of record for the structured spine: the course, its topics and subtopics, their order and schedule, status, timelines, and the read list with its verified content. The markdown files are the record for the narrative: the syllabus prose, why the course was sequenced as it is, reading annotations, and an append-only log of what changed and when. Nothing is duplicated except the course identifier and the syllabus version, which join the two. mem0 is used for recall of learner facts and is neither. The earlier wording, that the markdown files are the source of truth for course state, was written before that split existed and would now be read as making a transactional store subordinate to a set of files.

* Adapters for the channel, search, and models keep each vendor replaceable.

* The material verifier reuses the researcher’s search adapter and link checks to find alternatives, so there is one path for adding material to the read list.

* The dashboard has no separate backend. Its API routes live in the same FastAPI code as the webhook receiver.

* Outbox sends are idempotent, so a retry never produces a duplicate message.

## **9.3 Implementation Phases**

| Phase | Components | Dependencies | Priority |
| :---- | :---- | :---- | :---- |
| Phase 1 | Postgres tables, update ingestion (polling and webhook), worker skeleton, timers, outbox, Telegram adapter | A bot token from BotFather. No SIM, no subscription, and no host required for polling mode | P0 |
| Phase 2 | OpenRouter gateway, course planner with length check, syllabus approval, Exa research with link verification | Phase 1, Exa key, OpenRouter key | P0 |
| Phase 3 | Sessions, quiz engine and grader (text formats), spaced repetition, memory layer, calendar-aware slot picker | Phase 2, hosted mem0, Google Calendar OAuth | P0 |
| Phase 4 | Nudge policy module, weekly re-plan with approval, weekly Telegram summary, material verifier | Phase 3 | P1 |
| Phase 5 | Voice note answers, Next.js dashboard with settings and Supabase email OTP auth, Octen fallback | Phase 3, ElevenLabs key, Supabase project | P1 |
| Phase 6 | A/B testing of nudge cadences, cost tracking | Phase 4 | P2 |

# **10\. Decision Log**

| Area | Decision |
| :---- | :---- |
| Product name | Wiser |
| Positioning | Short topics, not long-running courses. Default course length is two weeks, with a warning at setup above three weeks |
| Scope | Single user, one course at a time, standalone (no TheAgentic library components) |
| Channel | Telegram Bot API (changed from WhatsApp through Unipile on 18 November 2026, see ADR 0005 and section 11.3) |
| Agent framework | LangGraph |
| Models | OpenRouter as gateway, Claude as default, switchable per task |
| Search and research | Exa, with Octen as fallback |
| Material verification | On request, Wiser grades a source for relevance and quality and summarises it. Low scorers are flagged as not worth reading and replaced with confirmed alternatives |
| Memory | Markdown files on the VPS for narrative, Postgres for learner facts, hosted mem0 as a recall index (ADR 0013) |
| Speech to text | ElevenLabs |
| Check-in timing | Agent picks slots from Google Calendar availability, outside quiet hours, and re-checks the calendar when the check-in fires. Fixed 19:00 slot when the calendar is unconnected or busy (ADR 0015). The calendar is connected from the dashboard through Composio (ADR 0023) |
| Quiet hours and settings | Set by the user on the dashboard. Replies within 15 minutes of the learner's message are exempt (ADR 0014) |
| Quiz formats | Multiple choice, explain it back, applied problems, voice note answers |
| Sessions | Open until answered, with the schedule sliding; `/endcourse` with confirmation ends a course early (21 November 2026) |
| Missed check-ins | Escalating nudges: up to three per missed session, pause after three missed days, cadence modular for A/B testing. A session is missed when not started by the end of the local day its check-in was first delivered |
| Re-planning | Generated automatically each week, applied after user approval. Re-paces and reinforces through reviews only, and moves the end date by at most 3 days in total (ADR 0019) |
| Reporting | Weekly summary on Telegram, detailed view on the dashboard |
| Dashboard | Next.js front end, backend logic in the FastAPI code, Supabase email OTP with a one-time Telegram account link |
| Hosting | Single VPS with Docker |
| Success measures | Course completion and quiz score trend |

# **11\. Decisions: Resolved and Open**

## **11.1 Resolved**

The eight decisions originally listed here were closed on 17 November 2026 during requirements discovery. The authoritative record, including the reasoning behind each one, is the appendix of docs/plans/implementation\_plan\_event-backbone\_1.md.

| \# | Decision | Resolution | Takes effect |
| :---- | :---- | :---- | :---- |
| 1 | Source of the agent's messaging identity | **Superseded on 18 November 2026 by ADR 0005.** The original answer was a second physical SIM. A Telegram bot needs no number: it is created through BotFather from an existing account. The dependency is removed, not reduced. | Phase 1 |
| 2 | SMS provider for dashboard login | No SMS provider is used. Dashboard login is Supabase email OTP. After onboarding the user links their Telegram account once, verified by an OTP delivered through the bot. The mechanism is unchanged by the channel switch; only the delivery channel differs. | Phase 5 |
| 3 | Default quiet hours | 22:00 to 08:00 local, applied until the user changes them on the dashboard. | Phase 1 for enforcement, Phase 5 for editing |
| 4 | Calendar unconnected or no free slot | Fall back to a fixed daily check-in slot from settings, outside quiet hours. The calendar is an optimisation, never a hard dependency, so the course cannot silently stall. | Phase 3 |
| 5 | Success metric targets | Lowered from the proposals in section 4 for the first course: at least 70% of planned sessions completed by the approved end date, and a positive week one to final week trend in the rolling quiz average. To be revisited once one course has run. | Measurement |
| 6 | Grading scale for source relevance and quality | A three-band verdict (worth reading, mixed, skip) with written justification, rather than numeric scores. Avoids false precision from a grader that cannot reliably distinguish adjacent points on a numeric scale, and removes the need for a tuned threshold. | Phase 4 |
| 7 | Handling of a low-scoring source | A skip verdict keeps the source on the read list marked not recommended, drops its quiz questions, and offers confirmed alternatives. This preserves the audit trail required by section 7.2 and leaves the user free to disagree with the grader. A mixed verdict keeps the source fully active with the caveat noted in the report. | Phase 4 |
| 8 | Automatic grading before a source is first suggested | No. The light fetch and relevance check at ingest stays as specified in section 5.2, and the full verification report runs only on request. Avoids paying to grade sources the user never opens. | Phase 2 for the ingest check, Phase 4 for the full report |

Where sections 4, 6.1 and 10 disagree with this table, this table governs. Two divergences are worth calling out explicitly:

* **Decision 2 supersedes Supabase phone auth.** Login is email OTP, and the Telegram account is linked once, verified through the bot, after onboarding.

* **Decision 6 supersedes the numeric grading implied in section 5.3.** There is no score and no threshold. The verifier returns one of three bands with its reasoning.

## **11.2 Resolved in Architecture Review**

The three items that surfaced during Phase 1 planning were closed on 17 November 2026. See docs/adr/ for the full reasoning.

| Item | Resolution |
| :---- | :---- |
| Inbound delivery durability | **Moot as of ADR 0005.** Telegram retains undelivered updates server-side for up to 24 hours regardless of transport, and a failing webhook accumulates them rather than dropping them. The reconciliation poll added for Unipile was removed and replaced by a webhook drain procedure. |
| Alert channel for operational failures | **Email through a transactional provider**, per ADR 0003 as amended. A Telegram bot was the original answer, chosen for sharing no failure mode with WhatsApp. ADR 0005 made Telegram the primary channel, destroying that independence, so the alert path moved to the only remaining component with no Telegram dependency. |
| Timezone source for quiet hours before the dashboard exists | An environment variable (ADR 0002), superseded by the settings record when the dashboard ships in Phase 5. |

No decisions remain open at the product level. Implementation-level questions are tracked in the Open Questions section of the relevant plan in docs/plans/.

## **11.3 Channel Change, 18 November 2026**

Version 1 moves from WhatsApp through Unipile to the Telegram Bot API. Recorded in ADR 0005.

**What prompted it.** The WhatsApp route required four external dependencies before anything could run: a second physical SIM, a Unipile account and subscription, a linked QR session, and a public HTTPS endpoint. It also carried an account-restriction risk that section 7.3 listed as a live concern and that no abstraction could remove.

**What it gains.** All four dependencies disappear. The bot needs no number. There is no session to drop and no subscription to pay. Polling mode needs no public endpoint, so Phase 1 can be built and demonstrated on a laptop. Telegram retains undelivered updates for 24 hours, which is a stronger inbound guarantee than the five bounded retries Unipile offered. Voice messages are natively supported, so the ElevenLabs plan is unaffected.

**What it costs, stated plainly.**

1. **Section 6.2's principle no longer holds.** "No new app is installed" was a real advantage: WhatsApp is near-universal, and the accountability loop depends on nudges actually being seen. Reach now rests on a personal habit rather than a near-certainty. This was assessed and accepted on the basis that Telegram is a daily app for this user. If that ever stops being true, the product's main differentiator fails, and that is a reason to revisit, not a detail.

2. **Exactly-once outbound delivery is no longer achievable** in the crash-during-send case, because a bot cannot read back its own messages. This is the one axis on which the Unipile design was stronger.

**What is unchanged.** Everything else. The event backbone, the worker, timers, quiet hours, the nudge policy, the memory layer, and every later phase are channel-agnostic by design, because a channel adapter was required from the first version of the plan.

# **12\. Change Log**

| Date | Version | Change |
| :---- | :---- | :---- |
| 17 November 2026 | Not recorded | The eight open product decisions were closed during requirements discovery (section 11.1) |
| 21 November 2026 | 1.7 | Brought in line with Phase 3 planning. Section 4 targets set to the decision 5 values. Sections 5.2, 5.3, 6.1, 7.1 and 10: learner facts held in Postgres with mem0 as a recall index called with `infer: false` (ADR 0013); quiet hours reply exemption of 15 minutes (ADR 0014); calendar free and busy scope with an encrypted token and a fire-time re-check (ADR 0015); sessions open until answered, `/endcourse`, and a definition of a missed session. Section 7.2: the append-only log plus backups replace git as the review trail, a recorded deviation (ADR 0013). Section 8.2 quiet hours benchmark narrowed by ADR 0014. Sections 9.1 and 9.2: phone auth corrected to email OTP |
| 24 November 2026 | 1.8 | Brought in line with Phase 4 architecture (ADRs 0017 to 0020). Section 4: completion is measured against the latest approved plan’s end date, which a re-plan can move by at most 3 days in total, with first-approval figures reported alongside. Section 5.3: re-plan scope, and nudges on days without progress, including sessions stalled mid-quiz. Section 10: re-planning row |
| 25 November 2026 | 1.9 | Brought in line with Phase 5 architecture (ADRs 0021 to 0024). Sections 6.1, 7.1, 9.1 and 10: Google Calendar connected through Composio with a wider grant and Composio payload logs, no Google token held by Wiser; ElevenLabs default retention recorded; Supabase tokens verified against JWKS |

*Document Version: 1.9   \|   Last Updated: 25 November 2026   \|   Author: Aman Sharma*

[image1]: <data:image/png;base64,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>