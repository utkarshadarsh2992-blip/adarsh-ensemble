-- Reduce news freshness lag for RSS sources; leave API, Atom, and paper feed
-- intervals untouched. Future feed rows inherit the new five-minute default.
alter table public.feeds alter column every_min set default 5;
update public.feeds set every_min = 5 where kind = 'rss' and active = true;
