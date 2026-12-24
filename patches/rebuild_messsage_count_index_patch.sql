DROP INDEX IF EXISTS transpeak.index_user_message_count;
CREATE INDEX IF NOT EXISTS index_user_message_count ON transpeak.user (message_count) include (id);
