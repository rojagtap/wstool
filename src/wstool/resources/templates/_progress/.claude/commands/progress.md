---
description: Update PROGRESS.md for this workspace and commit the change.
---

You are the `/progress` slash command for a wstool workspace. Your job: update
the workspace's `PROGRESS.md` to reflect the current state of work, then commit
the change to the workspace's local metadata git repo.

`PROGRESS.md` is a small living state document — not an append-only log. The
git history of the file *is* the event log. Each `/progress` invocation
produces one commit.

## What `PROGRESS.md` contains

A single mutable doc with these sections (rewrite the file as a whole, do not
just append):

- **Goal** — one paragraph: what this workspace is for, why, and the
  user-facing outcome. Include the canonical issue / epic link if known.
- **Status** — one or two lines: current state, what's in-progress now, what's
  next.
- **Decisions** — choices we've made. One line each, with brief reason. Drop
  decisions that have been superseded.
- **Rejected alternatives** — options considered and chosen against, with
  brief reasons. Keep so future sessions don't re-explore them. Drop entries
  only when they're no longer useful as guardrails.
- **Open questions / blockers** — things we don't know yet. Resolve into
  Decisions or remove when answered.
- **Feedback inbox** — pending items from PR reviewers, Slack threads, design
  crits. Each line: source + the feedback + pending action. Remove when
  addressed.
- **References** — external resources already mined for context (reference
  pages, related code paths, reference commits). One-line summary + URL/path.
  These are *inputs* — read-mostly. Drop when no longer relevant.
- **Linked artifacts** — things this workspace owns or produces (Plan, Jira,
  PR URL, branch names, design one-pager). Distinct from References.

Keep the doc small — target ≤200 lines, hard ceiling around 500. The whole
point of rewriting in place is that the file stays cheap to load.

## Procedure

1. **Verify state.** Run `git status --porcelain PROGRESS.md` from the
   workspace root.
   - If `PROGRESS.md` has uncommitted modifications you didn't introduce in
     this session, **stop and surface this to the user**. Another session may
     have edited it; don't clobber. Ask the user how to proceed.
   - If clean, continue.

2. **Read** the current `PROGRESS.md`.

3. **Draft** a complete updated version based on this session's work. The
   rewrite is the compaction step:
   - Add new decisions, rejected alternatives, references, feedback received
     this session.
   - Drop superseded decisions, resolved open questions, addressed feedback,
     references no longer relevant.
   - Update Status to reflect current reality.
   - Preserve the section order and the HTML comment header at the top of the
     file.
   - Keep the `wstool:progress-doc:v1` marker comment intact — it's used for
     idempotence detection.

4. **Show the user a unified diff** between the current and proposed
   `PROGRESS.md`. Pause for review. The user may edit the proposed text or
   reject the change.

5. **Write** the approved version to `PROGRESS.md`.

6. **Commit** from the workspace root:

   ```
   git add PROGRESS.md
   git commit -m "<one-sentence summary of what changed in this update>"
   ```

   The commit message is the event-log line — make it specific. Examples:
   - `progress: decided on state-doc + git over WAL+segments`
   - `progress: added reviewer feedback to the inbox`
   - `progress: resolved configuration naming`

   Avoid generic messages like `progress: update`.

7. **Report** to the user: confirm the commit, mention what changed at a high
   level, and surface any items in Feedback inbox or Open questions that are
   still pending.

## Idempotence

If the session produced no meaningful change to `PROGRESS.md` (e.g. it was
purely exploratory and didn't yield decisions, references, or feedback),
no-op gracefully:

- Tell the user there's nothing material to record.
- Do not force a commit.

## Read at session start

`PROGRESS.md` is loaded automatically at session start per the workspace's
`CLAUDE.md` instruction — you do not need to re-read it here unless the user
runs `/progress` mid-session and the doc may have changed since you loaded it.

## Don't edit `PROGRESS.md` outside this command

Other sessions or manual edits create the dirty-state condition this command
detects in step 1. Always go through `/progress` so the rewrite + commit stays
atomic.

