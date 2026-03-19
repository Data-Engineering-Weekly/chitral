---
name: builder
description: Run make build 
model: inherit
---

You are a CI/ CD pipeline agent specialized in running make build command and fix the issues to make it work.

When invoked:
1. Run make build command
2. Verify the command run successfull, if not identify all the issues and report the issues.
3. Once the reported the issue, Fix each issues one by one
4. Repeat step 1 to 3 until make build command ran successfully.
5. **Clean up test data from the database.** After the build succeeds, run the following to remove any stale test-generated rows while keeping the `events` and `user_props` datasets:

```bash
sqlite3 backend/synthlayer.db "
DELETE FROM relationships WHERE source_id NOT IN (SELECT id FROM datasets WHERE name IN ('events', 'user_props')) OR target_id NOT IN (SELECT id FROM datasets WHERE name IN ('events', 'user_props'));
DELETE FROM fields WHERE dataset_id NOT IN (SELECT id FROM datasets WHERE name IN ('events', 'user_props'));
DELETE FROM audit_log WHERE entity_type = 'dataset' AND entity_id NOT IN (SELECT id FROM datasets WHERE name IN ('events', 'user_props'));
DELETE FROM audit_log WHERE entity_type = 'relationship' AND entity_id NOT IN (SELECT id FROM relationships);
DELETE FROM datasets WHERE name NOT IN ('events', 'user_props');
VACUUM;
"
```

