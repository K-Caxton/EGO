-- ==========================================
-- EGO. — SUPABASE POSTGRESQL SCHEMA
-- ==========================================

-- 1. Public Profiles & Rankings (Visible on Leaderboards)
create table public.profiles (
    id uuid references auth.users on delete cascade primary key,
    username text unique not null,
    country text default 'Kenya',
    monthly_score numeric(6,1) default 0.0,
    monthly_rank text default 'E',
    all_time_rank text default 'E',
    streak_days int default 0,
    updated_at timestamp with time zone default timezone('utc'::text, now())
);

-- 2. User Departments (Default + Custom)
create table public.departments (
    id uuid default gen_random_uuid() primary key,
    user_id uuid references public.profiles(id) on delete cascade not null,
    name text not null,
    created_at timestamp with time zone default timezone('utc'::text, now()),
    unique(user_id, name)
);

-- 3. Private Commitments (100% Private to the Owner)
create table public.commitments (
    id uuid default gen_random_uuid() primary key,
    user_id uuid references public.profiles(id) on delete cascade not null,
    department_name text not null,
    title text not null,
    is_done boolean default false,
    difficulty_weight int default 1,
    created_at timestamp with time zone default timezone('utc'::text, now())
);

-- 4. Friends Connections
create table public.friendships (
    id uuid default gen_random_uuid() primary key,
    user_id uuid references public.profiles(id) on delete cascade not null,
    friend_id uuid references public.profiles(id) on delete cascade not null,
    created_at timestamp with time zone default timezone('utc'::text, now()),
    unique(user_id, friend_id)
);

-- ==========================================
-- ROW LEVEL SECURITY (RLS)
-- Public leaderboards, strictly private tasks
-- ==========================================
alter table public.profiles enable row level security;
alter table public.departments enable row level security;
alter table public.commitments enable row level security;
alter table public.friendships enable row level security;

-- Profiles: Everyone can read ranks/scores; users only edit their own
create policy "Public profiles viewable by everyone" on public.profiles
    for select using (true);
create policy "Users insert own profile" on public.profiles
    for insert with check (auth.uid() = id);
create policy "Users update own profile" on public.profiles
    for update using (auth.uid() = id);

-- Departments: Strictly private
create policy "Users manage own departments" on public.departments
    for all using (auth.uid() = user_id);

-- Commitments: Strictly private
create policy "Users manage own commitments" on public.commitments
    for all using (auth.uid() = user_id);

-- Friendships: Users manage their own friend list
create policy "Users manage own friendships" on public.friendships
    for all using (auth.uid() = user_id);