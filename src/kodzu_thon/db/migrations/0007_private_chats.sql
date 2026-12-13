-- Private chats are recorded too (stored under the other person's user id). Only `chats`
-- is touched, and it is small, so re-validating the constraint is instant.
ALTER TABLE chats DROP CONSTRAINT chats_type_check;
ALTER TABLE chats ADD CONSTRAINT chats_type_check
  CHECK (type IN ('group', 'supergroup', 'channel', 'private'));
