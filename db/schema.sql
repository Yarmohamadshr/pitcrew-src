-- PitCrew database (Postgres on Supabase). SPEC §5, DESIGN §4–5.
--
-- Everything lives in its own schema, "pitcrew", NOT in "public". Supabase automatically
-- publishes the "public" schema through its REST API, reachable with the anon key that sits in
-- browsers. A private schema is reachable only by the gate's direct database connection.
--
-- The rules that protect money and history are written as CONSTRAINTS, so the database itself
-- refuses bad data even if our Python has a bug:
--   orders.stripe_session_id UNIQUE ............ one order per payment (DESIGN §5)
--   one active hold / one active order per car .. two shoppers can't get one car
--   actions.idempotency_key UNIQUE .............. gate step 2: "twice = once"
--   audit: no UPDATE, no DELETE ................. history can't be rewritten
--
-- Safe to run twice: everything is "if not exists" / "or replace".
-- Money columns keep 8 decimals: one small Haiku call costs ~$0.00003 (4 decimals rounded it to 0).

create schema if not exists pitcrew;
set search_path = pitcrew;

-- ------------------------------------------------------------- inventory

create table if not exists inventory_versions (
  version      text primary key check (version ~ '^[a-f0-9]{64}$'),  -- sha256 of inventory.csv
  row_count    int  not null check (row_count > 0),
  imported_at  timestamptz not null default now()
);

create table if not exists cars (
  stock_no          text primary key check (stock_no ~ '^CM-\d{4}$'),
  vin               text not null unique check (length(vin) = 17),
  year              int  not null check (year between 1980 and 2030),
  make              text not null,
  model             text not null,
  trim              text not null,
  body              text not null,
  drivetrain        text not null,
  transmission      text not null,
  fuel              text not null,
  mileage           int  not null check (mileage >= 0),
  price_usd         int  not null check (price_usd > 0),       -- already includes the $599 doc fee
  exterior_color    text not null,
  seats             int  not null check (seats between 1 and 15),
  features          text not null,                              -- "AWD; backup camera; roof rails"
  photo_id          text,
  photo_note        text,
  status            text not null default 'available'
                    check (status in ('available', 'hold', 'reserved', 'sold')),
  status_changed_at timestamptz not null default now(),
  inventory_version text not null references inventory_versions(version)
);

-- ------------------------------------------------------------- runs (the crew's work)

create table if not exists runs (
  run_id            text primary key check (run_id ~ '^run_[a-z0-9]{12}$'),
  status            text not null default 'running'
                    check (status in ('running', 'paused', 'done', 'failed')),
  failure_reason    text,
  brand_doc_version int,                                        -- FK added below
  inventory_version text references inventory_versions(version),
  build_id          text check (build_id ~ '^bld_[a-z0-9]{12}$'),
  budget_usd        numeric(12,8) not null default 5.00,
  cost_usd          numeric(12,8) not null default 0 check (cost_usd >= 0),
  trace_id          text check (trace_id ~ '^[a-f0-9]{32}$'),
  started_by        uuid,                                       -- Supabase user who clicked Start
  started_at        timestamptz not null default now(),
  finished_at       timestamptz,
  check (status <> 'failed' or failure_reason is not null)      -- a failure always says why
);

create table if not exists brand_docs (
  version        int generated always as identity primary key,  -- v1, v2, ... never reused
  body           jsonb not null,
  created_by_run text references runs(run_id),
  created_at     timestamptz not null default now()
);

do $$ begin
  alter table runs add constraint runs_brand_doc_fk
    foreign key (brand_doc_version) references brand_docs(version);
exception when duplicate_object then null; end $$;

create table if not exists steps (                              -- resume: finished steps are skipped
  run_id      text not null references runs(run_id),
  step        text not null,                                    -- "strategist", "marketer", ...
  output      jsonb not null,
  finished_at timestamptz not null default now(),
  primary key (run_id, step)
);

create table if not exists model_calls (
  id         bigint generated always as identity primary key,
  run_id     text not null references runs(run_id),
  agent      text not null check (agent in ('strategist', 'web_builder', 'marketer', 'ops', 'gate')),
  model      text not null,
  tokens_in  int  not null check (tokens_in >= 0),
  tokens_out int  not null check (tokens_out >= 0),
  cost_usd   numeric(12,8) not null check (cost_usd >= 0),
  ms         int  not null check (ms >= 0),
  trace_id   text,
  at         timestamptz not null default now()
);

create table if not exists tokens (                             -- capability tokens (we store the hash only)
  token_hash text primary key check (token_hash ~ '^[a-f0-9]{64}$'),
  run_id     text not null references runs(run_id),
  agent      text not null,
  actions    text[] not null,
  expires_at timestamptz not null,
  strikes    int  not null default 0 check (strikes between 0 and 3),
  revoked    bool not null default false
);

-- ------------------------------------------------------------- the gate's record

create table if not exists actions (                            -- gate step 2: one row per idempotency key
  action_id       text primary key check (action_id ~ '^act_[a-z0-9]{12}$'),
  idempotency_key text not null unique,
  run_id          text references runs(run_id),
  agent           text not null,
  action          text not null check (action in
                  ('deploy_site', 'publish_post', 'enable_checkout', 'send_email', 'unpublish')),
  status          text not null,                                -- check: actions_status_check below
  attempt         int  not null default 1,                      -- +1 each retry after refused/failed
  payload         jsonb not null,                               -- what to execute once approved
  checks          jsonb not null default '[]',                  -- honesty-check results (step 3)
  result          jsonb,
  verified        bool,
  created_at      timestamptz not null default now(),
  finished_at     timestamptz,
  check (status <> 'done' or verified is true)                 -- "done" means verified (DESIGN §3)
);
-- Day 6: 'switched_off' = the owner turned an enabled feature off again (checkout). Like
-- refused/failed it lets the agent ask again, which runs the approval + the probe again.
alter table actions drop constraint if exists actions_status_check;
alter table actions add constraint actions_status_check check (status in
  ('pending_approval', 'running', 'done', 'refused', 'failed', 'switched_off'));

create table if not exists approvals (
  approval_id text primary key check (approval_id ~ '^apr_[a-z0-9]{12}$'),
  action_id   text not null references actions(action_id),
  attempt     int  not null default 1,
  decision    text check (decision in ('approve', 'reject')),       -- null = still waiting
  reason      text,
  user_id     uuid,                                                 -- the real Supabase user
  created_at  timestamptz not null default now(),
  decided_at  timestamptz,
  check ((decision is null) = (decided_at is null)),
  check (decision is null or user_id is not null),                  -- no anonymous approvals
  unique (action_id, attempt)                                       -- one approval per attempt: a double click counts once
);

create table if not exists audit (                              -- append-only: every outcome, refusals too
  audit_id    bigint generated always as identity primary key,
  action_id   text references actions(action_id),               -- null when refused before step 2
  run_id      text,
  agent       text,
  action      text not null,
  payload     jsonb,
  checks      jsonb not null default '[]',                      -- which layer passed/blocked + rule
  outcome     text not null,                                    -- done / refused / failed / ...
  approver_id uuid,
  verified    bool,
  model       text,
  tokens_in   int,
  tokens_out  int,
  cost_usd    numeric(12,8) not null default 0,
  trace_id    text not null check (trace_id ~ '^[a-f0-9]{32}$'),
  at          timestamptz not null default now()
);

create or replace function forbid_change() returns trigger language plpgsql as $$
begin
  raise exception '% is append-only: % refused', tg_table_name, tg_op;
end $$;

drop trigger if exists audit_append_only on audit;
create trigger audit_append_only before update or delete on audit
  for each row execute function forbid_change();

-- ------------------------------------------------------------- money

create table if not exists holds (                              -- the 30-minute checkout hold
  hold_id           text primary key check (hold_id ~ '^hld_[a-z0-9]{12}$'),
  stock_no          text not null references cars(stock_no),
  stripe_session_id text not null unique,
  visitor_id        text not null,
  build_id          text not null,
  state             text not null default 'active' check (state in ('active', 'paid', 'expired')),
  expires_at        timestamptz not null,
  created_at        timestamptz not null default now()
);
create unique index if not exists one_active_hold_per_car
  on holds (stock_no) where state = 'active';
create unique index if not exists one_active_hold_per_visitor
  on holds (visitor_id) where state = 'active';

create table if not exists orders (
  order_id          text primary key check (order_id ~ '^ord_[a-z0-9]{12}$'),
  reservation_no    text not null unique check (reservation_no ~ '^CM-R-\d{5}$'),
  stripe_session_id text not null unique,                       -- THE money rule: one order per payment
  hold_id           text references holds(hold_id),
  stock_no          text not null references cars(stock_no),
  kind              text not null default 'reservation' check (kind in ('reservation', 'service')),
  state             text not null default 'active' check (state in ('active', 'completed', 'refunded', 'expired')),
  deposit_usd       int  not null check (deposit_usd > 0),       -- from config, never from a request
  price_shown_usd   int,                                         -- what the page showed (tracing)
  build_id          text,
  inventory_version text references inventory_versions(version),
  first_name        text check (first_name ~ '^[A-Za-z\- ]{1,40}$'),
  email             text,
  created_at        timestamptz not null default now()
);
create unique index if not exists one_active_reservation_per_car
  on orders (stock_no) where state = 'active' and kind = 'reservation';

create table if not exists emails (                             -- "sending" is saved BEFORE the call
  idempotency_key text primary key,
  kind            text not null check (kind in ('launch', 'follow_up')),
  order_id        text references orders(order_id),
  state           text not null check (state in ('sending', 'sent', 'unknown')),
  provider_id     text,
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now()
);

-- ------------------------------------------------------------- operations

create table if not exists alerts (
  alert_id    bigint generated always as identity primary key,
  level       text not null check (level in ('critical', 'warning', 'info')),
  kind        text not null,                                    -- "webhook_bad_signature", ...
  todo        text not null,                                    -- the "what to do" line; no line, no alert
  trace_id    text,
  count       int  not null default 1,                          -- fires once, then counts up
  first_at    timestamptz not null default now(),
  last_at     timestamptz not null default now(),
  resolved_at timestamptz,
  resolved_by uuid
);
create unique index if not exists one_open_alert_per_kind
  on alerts (kind) where resolved_at is null;
-- Day 8: closing an alert needs a note saying why ("eval red-team", "fixed in c87d3b0"), so the
-- record explains itself months later. Old rows closed before this rule have no note (not valid).
alter table alerts add column if not exists resolution text;
alter table alerts drop constraint if exists alerts_resolution_check;
alter table alerts add constraint alerts_resolution_check
  check (resolved_at is null or resolution is not null) not valid;

create table if not exists site_bundles (                       -- the exact files a deploy will publish
  sha256      text primary key check (sha256 ~ '^[a-f0-9]{64}$'), -- = DeploySite.bundle_sha256
  build_id    text not null check (build_id ~ '^bld_[a-z0-9]{12}$'),
  run_id      text not null references runs(run_id),            -- the first run that uploaded it
  bundle      text not null,                                    -- SiteBundle JSON, byte for byte
  file_count  int  not null check (file_count between 1 and 60),
  created_at  timestamptz not null default now()
);

create table if not exists heartbeat (                          -- dead man's switch: alert after 26 h
  name        text primary key,
  last_ran_at timestamptz not null
);

-- Day 8: a TEST run (start_crew false: the eval plays the agents) vs a real launch. Mission Control
-- shows launches; tests stay one click away. Old rows: a run with crew steps was a launch.
do $$ begin
  if not exists (select 1 from information_schema.columns
                 where table_schema = 'pitcrew' and table_name = 'runs' and column_name = 'test') then
    alter table runs add column test bool not null default false;
    update runs r set test = not exists (select 1 from steps s where s.run_id = r.run_id);
  end if;
end $$;

-- Day 9: a run is a full LAUNCH or a FOLLOW-UP (one Marketer writes one email after a paid order).
-- One follow-up run per order, ever: a resent webhook can't start a second email.
alter table runs add column if not exists kind text not null default 'launch';
alter table runs add column if not exists order_id text references orders(order_id);
do $$ begin
  if not exists (select 1 from pg_constraint where conname = 'runs_kind_check') then
    alter table runs add constraint runs_kind_check check (
      (kind = 'launch' and order_id is null) or (kind = 'follow_up' and order_id is not null));
  end if;
end $$;
create unique index if not exists one_followup_per_order on runs (order_id) where kind = 'follow_up';
-- Day 10: resume a launch the crew lost (gate/resume.py). resumes = how many times it was handed back;
-- the heartbeat resumes once, the claim (resumes = old value) makes two resumers at once start it once.
alter table runs add column if not exists resumes int not null default 0 check (resumes >= 0);
alter table runs add column if not exists resumed_at timestamptz;
-- which gate (and so which crew) started the run: the laptop and Fly share this database, and a gate
-- must never hand another environment's run to ITS crew. null (older runs) = never auto-resumed.
alter table runs add column if not exists started_on text check (started_on in ('fly', 'local'));

create table if not exists members (                            -- Day 8: who is staff, and with which role
  user_id    uuid primary key,                                  -- = auth.users.id (Supabase Auth)
  email      text not null,
  role       text not null check (role in ('owner', 'viewer')), -- owner: approve, start, switch off; viewer: look
  created_at timestamptz not null default now()
);
-- Add a member (once, by hand, after creating the user in Supabase → Authentication → Users):
--   insert into pitcrew.members (user_id, email, role) select id, email, 'viewer' from auth.users where email = '...';

-- Supabase turns on Row Level Security warnings for exposed tables; ours are not exposed
-- (private schema), but we turn RLS on anyway with no policies = deny all via the API.
do $$ declare t text; begin
  for t in select tablename from pg_tables where schemaname = 'pitcrew' loop
    execute format('alter table pitcrew.%I enable row level security', t);
  end loop;
end $$;
