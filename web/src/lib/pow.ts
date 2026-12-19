// The sign-up puzzle (GET /v1/signup/challenge, app/api/signup_guard.py):
// find the number from 0 to maxnumber whose SHA-256(salt + number) is the
// challenge. The ALTCHA scheme, written here so the page needs no outside
// package. About a second for one person; real work for a bot sending
// thousands. Uses crypto.subtle where the browser has it (https), else
// the pure SHA-256 in ./sha256.

import { sha256 } from "./sha256";

export interface Challenge {
  algorithm: "SHA-256";
  challenge: string;
  salt: string;
  signature: string;
  maxnumber: number;
}

export interface Proof extends Challenge {
  number: number;
}

function hex(bytes: Uint8Array): string {
  let out = "";
  for (const b of bytes) out += b.toString(16).padStart(2, "0");
  return out;
}

/** Searches for the answer; null when there is none up to maxnumber
 * (a broken puzzle) or `signal` was aborted. */
export async function solve(challenge: Challenge, signal?: AbortSignal): Promise<Proof | null> {
  const target = challenge.challenge.toLowerCase();
  for (let number = 0; number <= challenge.maxnumber; number++) {
    if (signal?.aborted) return null;
    if (hex(await sha256(`${challenge.salt}${number}`)) === target) {
      return { ...challenge, number };
    }
  }
  return null;
}
