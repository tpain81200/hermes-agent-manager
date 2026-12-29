// Which agents' main conversations have something new. The server keeps up to when each was read (server/reads.py), so
// that reading on one device counts on all of them. The copy in this browser covers the time without a connection.
import { api, storage } from './util.js';

const server = new Map(); // agent -> what the server knows
const key = (profile) => `chats.seen.${profile}`;
const known = (profile) => Math.max(server.get(profile) || 0, storage.get(key(profile), 0) || 0);

/** The server says up to when this conversation was read. True when that is news. */
export function heard(profile, at) {
  if (typeof at !== 'number' || at <= (server.get(profile) || 0)) return false;
  server.set(profile, at);
  return true;
}

/** Has the agent said something that was on no screen yet? `row` is its main conversation in the list. */
export function unread(row) {
  const m = row?.last_message;
  if (!m || m.role === 'user' || !m.ts) return false;
  heard(row.profile, row.read_at);
  if (typeof row.read_at !== 'number' && storage.get(key(row.profile), null) === null) storage.set(key(row.profile), m.ts); // an older server
  return m.ts > known(row.profile) + 0.001;
}

/** Messages up to `at` were on the screen. */
export function mark(profile, sid, at) {
  if (!at) return;
  const fresh = at > known(profile);
  if (fresh) storage.set(key(profile), at);
  if (at > (server.get(profile) || 0) + 0.001) {
    const before = server.get(profile);
    server.set(profile, at);
    // Not told: the next message, or coming back to the page, tries again.
    api('/api/chat/read', { body: { profile, session_id: sid, at } }).catch(() => { if (server.get(profile) === at) before ? server.set(profile, before) : server.delete(profile); });
  }
  return fresh;
}
