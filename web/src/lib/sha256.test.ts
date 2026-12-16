import { b64url, sha256, sha256Pure } from "./sha256";

const hex = (bytes: Uint8Array) => [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
const enc = (s: string) => new TextEncoder().encode(s);

describe("sha256", () => {
  it("matches the standard test vectors without crypto.subtle", () => {
    expect(hex(sha256Pure(enc("")))).toBe("e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
    expect(hex(sha256Pure(enc("abc")))).toBe("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    expect(hex(sha256Pure(enc("abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq")))).toBe(
      "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1",
    );
    // Longer than one block, with multi-byte characters.
    const long = "שלום ".repeat(40);
    expect(hex(sha256Pure(enc(long)))).toHaveLength(64);
  });

  it("gives the same answer as crypto.subtle", async () => {
    const input = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk";
    const subtle = new Uint8Array(await crypto.subtle.digest("SHA-256", enc(input)));
    expect(hex(await sha256(input))).toBe(hex(subtle));
    expect(hex(sha256Pure(enc(input)))).toBe(hex(subtle));
  });

  it("encodes base64url without padding", () => {
    // RFC 7636 appendix B.
    const verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk";
    expect(b64url(sha256Pure(enc(verifier)))).toBe("E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM");
  });
});
