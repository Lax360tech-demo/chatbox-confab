# Phase 1 Production MongoDB Index Migration Plan

> **SAFETY:** Do NOT run this plan automatically at application startup or before completing a verified dry-run data migration (`migrate_legacy_to_default_tenant(db, dry_run=True)`). Execute during a scheduled maintenance window after taking a MongoDB Atlas snapshot.

## 1. Prerequisites
1. Full MongoDB Atlas backup/snapshot completed.
2. `POST /api/tenants/migration/dry-run` executed and reviewed:
   - `truncated == false` for every collection.
   - `total_skipped_ambiguous == 0` (all ambiguous records manually resolved).
3. Data migration applied with `dry_run=False` so every document in all 14 tenant-scoped collections has an explicit non-empty `tenant_id`.
4. Second dry-run confirms `total_candidates == 0`.

## 2. Legacy Single-Tenant Unique Indexes to Replace
These pre-Phase-1 global unique indexes prevent a second tenant from reusing overlapping phone numbers, usernames, meeting codes, or category names:

| Collection | Legacy Index (DROP only after migration) | Replacement Compound Unique Index (already added in `mongodb.py`) |
|---|---|---|
| `users` | `phone_number_1` | `("tenant_id", 1), ("phone_number", 1)` unique |
| `users` | `username_1` | `("tenant_id", 1), ("username", 1)` unique |
| `contacts` | `owner_id_1_phone_number_1` | `("tenant_id", 1), ("owner_id", 1), ("phone_number", 1)` unique |
| `meetings` | `code_1` | `("tenant_id", 1), ("code", 1)` unique |
| `categories` | `user_id_1_category_name_1` | `("tenant_id", 1), ("user_id", 1), ("category_name", 1)` unique |

## 3. Rollout Steps
1. Verify all new compound indexes exist and are valid in MongoDB Atlas (`db.<col>.getIndexes()`).
2. Drop the 5 legacy single-tenant unique indexes listed above using `db.<col>.dropIndex("<name>")`.
3. Update `backend/app/database/mongodb.py` in a follow-up commit to stop recreating the 5 legacy single-tenant unique indexes on startup.
4. Run smoke tests:
   - Verify LAX360 login, contacts, conversations, messages, groups, polls, meetings, and uploads.
   - Verify a second tenant can register with the same `username` / `phone_number` as a LAX360 user without `DuplicateKeyError`.

## 4. Rollback Plan
- If issues occur before onboarding a second tenant with overlapping identifiers, recreate the 5 legacy single-tenant unique indexes or restore the Atlas snapshot.
- Do not drop compound tenant-scoped indexes after multi-tenant data exists.
