-- "declined": Tylor turned the role down ("rejected" means the company did). Unlike 'closed', a
-- declined job never returns to the board when its posting reopens.
alter table jobs drop constraint if exists jobs_stage_check;
alter table jobs add constraint jobs_stage_check check (stage in
    ('new','shortlisted','applied','interview','offer','rejected','closed','declined'));
alter table jobs add column if not exists decline_reason text;
alter table jobs add column if not exists declined_at timestamptz;
create index if not exists jobs_declined_idx
    on jobs (lower(trim(company)), lower(trim(title))) where stage = 'declined';
