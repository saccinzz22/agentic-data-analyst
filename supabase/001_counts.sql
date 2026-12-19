begin;
create schema if not exists analyst_stats;
revoke all on schema analyst_stats from public, anon, authenticated;
create table if not exists analyst_stats.daily (
  day date not null, event text not null check (event in ('sample','upload','query','clarify')),
  uses bigint not null default 1, primary key (day,event)
);
alter table analyst_stats.daily enable row level security;
revoke all on analyst_stats.daily from public, anon, authenticated;
create or replace function public.analyst_increment(kind text)
returns void language sql security definer set search_path = '' as $$
  insert into analyst_stats.daily as d(day,event) values (current_date,kind)
  on conflict (day,event) do update set uses=d.uses+1;
  delete from analyst_stats.daily where day < current_date - 90;
$$;
revoke execute on function public.analyst_increment(text) from public, anon, authenticated;
grant execute on function public.analyst_increment(text) to service_role;
commit;
