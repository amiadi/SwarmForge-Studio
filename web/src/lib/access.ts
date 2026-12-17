// What a person may do with a swarm, from their level on it
// (app/api/access.py): view < run < edit < own.
import type { Swarm, SwarmLevel } from "./types";

const RANK: Record<SwarmLevel, number> = { view: 1, run: 2, edit: 3, own: 4 };

export function atLeast(level: SwarmLevel | null | undefined, needed: SwarmLevel): boolean {
  return Boolean(level) && RANK[level as SwarmLevel] >= RANK[needed];
}

/** The caller's level on a swarm. A server from before teams sends none:
 * then the role decides, as it did then. */
export function levelOf(swarm: Pick<Swarm, "my_access"> | undefined, roleFallback: SwarmLevel | null): SwarmLevel | null {
  if (!swarm) return null;
  return swarm.my_access === undefined ? roleFallback : swarm.my_access;
}

export function roleLevel(canEdit: boolean, isAdmin: boolean): SwarmLevel {
  return isAdmin ? "own" : canEdit ? "edit" : "view";
}
