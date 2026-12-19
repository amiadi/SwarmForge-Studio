import { sha256 } from "./sha256";
import { solve } from "./pow";

async function made(number: number) {
  const salt = "0123456789abcdef01234567?expires=9999999999";
  const bytes = await sha256(`${salt}${number}`);
  const challenge = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return { algorithm: "SHA-256" as const, challenge, salt, signature: "sig", maxnumber: 500 };
}

describe("sign-up puzzle", () => {
  it("finds the number the server picked", async () => {
    const proof = await solve(await made(321));
    expect(proof?.number).toBe(321);
    expect(proof?.signature).toBe("sig");
  });

  it("gives up past maxnumber or when stopped", async () => {
    expect(await solve({ ...(await made(321)), maxnumber: 100 })).toBeNull();
    const stop = new AbortController();
    stop.abort();
    expect(await solve(await made(3), stop.signal)).toBeNull();
  });
});
