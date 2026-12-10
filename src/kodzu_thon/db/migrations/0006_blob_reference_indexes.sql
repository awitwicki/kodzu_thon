-- Web /storage purge deletes rows from blobs. Each delete makes the four foreign keys
-- look up the referencing column; without these indexes that is a sequential scan of
-- messages per deleted blob.
CREATE INDEX IF NOT EXISTS messages_media_blob_idx ON messages (media_blob_id)
  WHERE media_blob_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS message_edits_old_blob_idx ON message_edits (old_media_blob_id)
  WHERE old_media_blob_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS users_photo_blob_idx ON users (photo_blob_id)
  WHERE photo_blob_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS chats_photo_blob_idx ON chats (photo_blob_id)
  WHERE photo_blob_id IS NOT NULL;
