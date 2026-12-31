-- Existing jobs start unread. Only an explicit review hides a New card.
alter table jobs add column if not exists reviewed_at timestamptz;
