import { createClient } from "@supabase/supabase-js";

// Public values, baked in at build time. The anon key is designed to be
// public; every request is checked by the Wiser API, which accepts only the
// configured email (ADR 0022 decision 7).
const url = process.env.NEXT_PUBLIC_SUPABASE_URL || "";
const anonKey = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY || "";

export const supabaseConfigured = Boolean(url && anonKey);
export const supabase = supabaseConfigured ? createClient(url, anonKey) : null;

// Dashboard M17, local development only. With the API started with
// WISER_DASHBOARD_FAKES=true (refused in production), `npm run dev` with
// NEXT_PUBLIC_WISER_DEV_TOKEN=wiser-dev-token signs in with no Supabase.
export const devToken = process.env.NEXT_PUBLIC_WISER_DEV_TOKEN || "";
