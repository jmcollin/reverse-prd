# Multi-stack & multi-source-of-truth systems

Read this when the system has several stacks, several services sharing data, or several places that can hold the same business fact.

## What to map

- **Bridges**: shared tables, shared sessions/cookies, shared cache keys, queues, webhooks, HTTP calls between stacks, cron-driven sync scripts.
- **Ownership**: for each shared entity, which system creates it, which one updates it, which one is read by users.
- **Dual sources of truth**: name every fact stored in two places (e.g. order status in both stacks). State which wins and how divergence is detected.

## Extra checks

- **Invariant I4 is mandatory** for every domain that holds a bridge, whatever its priority: durable divergence without reconciliation is a top risk.
- **Partial failure across stacks**: entity created in stack A, the matching process in stack B fails (and the reverse). Is there a retry, a compensating action, a reconciliation job, a manual procedure — or nothing?
- **Clock and ordering**: events from both stacks can arrive out of order; check whether status updates can go backwards.
- **Auth across stacks**: how identity and roles are propagated; can one stack trust a claim the other did not verify?

## Stack-specific hints

The method does not depend on the stack: citations are file and line ranges at a commit, and every check is about behaviour (who can call it, what it writes, what happens when it runs twice or fails). These hints only say where each ecosystem tends to hide the behaviour; use the one that matches, ignore the rest.

- **Python (Django, Flask, FastAPI, Celery)**: middleware and decorators that decide access (`@login_required`, dependency injection in FastAPI), ORM `save()` signals that write elsewhere, `transaction.atomic` scope, Celery `autoretry_for` / `acks_late` (a task that runs twice), `except Exception: pass`, settings switched by environment variables.
- **Go**: goroutines started without a wait or error path, `context` cancellation that skips the write, `if err != nil { return nil }` that turns a failure into success, `sql.Tx` not rolled back, HTTP handlers registered in `main` or a router file (the access check is a middleware chain), retries in the client library.
- **Rust**: `unwrap()` / `expect()` that panics a worker, `let _ =` or `.ok()` that drops an error, `tokio::spawn` tasks whose result nobody awaits, `unsafe` blocks, feature flags (`#[cfg(feature = …)]`) that change behaviour per build, serde defaults that fill a missing field.
- **Java / Kotlin (Spring)**: `@Transactional` boundaries (self-invocation skips them), `@PreAuthorize` and security filter chains, `@Retryable`, `@Async`, scheduled jobs (`@Scheduled`) on every instance.
- **Ruby (Rails)**: `before_action` filters and `skip_before_action`, callbacks (`after_commit`) that write elsewhere, Sidekiq retries, `rescue => e` without a re-raise.
- **PHP / TypeScript**: see the two hybrids below.
- **PrestaShop 1.x (legacy) + Laravel / Lumen hybrid**: look for direct SQL on `ps_*` tables from Laravel, hooks/overrides in PrestaShop modules calling Laravel, shared MySQL schemas, order states stored as history rows rather than a current-state column, and admin configuration values (`Configuration` table) that switch behavior.
- **NestJS / modular backends**: inter-module calls, `EventEmitter` and message-broker handlers, queue processors (retry/backoff options, DLQ configuration), transactions spanning several repositories, and cross-module data consistency.
- **Event-sourced components**: projections vs event streams as source of truth, subscription checkpoints, replay behavior and idempotency of handlers.

## Dossier additions

- Section 4: explicit bridge map (diagram) between stacks.
- Section 7: reconciliation inventory per bridge.
- Section 9: cross-system consistency risks and missing reconciliation.
