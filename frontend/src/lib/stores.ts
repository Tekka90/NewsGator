import { writable } from 'svelte/store';
import type { User } from './types';

// LLM processing paused by an admin (maintenance); kept live by the activity SSE stream
export const llmPaused = writable(false);
export const currentUser = writable<User | null>(null);
