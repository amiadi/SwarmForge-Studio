import { api, ApiError, parseSse, setCurrentSpace, setSignedOutHandler } from "./api";

function signInFor(seconds: number) {
  sessionStorage.setItem("sf.tokens", JSON.stringify({ access_token: "tok", expires_at: Date.now() + seconds * 1000 }));
}

afterEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  vi.restoreAllMocks();
});

describe("api", () => {
  it("sends the token and the chosen space", async () => {
    signInFor(600);
    setCurrentSpace("org-2");
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("[]", { status: 200 }));
    await api("/v1/swarms");
    const headers = fetchMock.mock.calls[0][1]?.headers as Headers;
    expect(headers.get("Authorization")).toBe("Bearer tok");
    expect(headers.get("X-SwarmForge-Org")).toBe("org-2");
  });

  it("leaves the space header off in the home space", async () => {
    signInFor(600);
    setCurrentSpace(null);
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}", { status: 200 }));
    await api("/v1/me");
    expect((fetchMock.mock.calls[0][1]?.headers as Headers).has("X-SwarmForge-Org")).toBe(false);
  });

  it("signs in again on 401", async () => {
    signInFor(600);
    const handler = vi.fn();
    setSignedOutHandler(handler);
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response('{"detail":"expired"}', { status: 401 }));
    await expect(api("/v1/me")).rejects.toBeInstanceOf(ApiError);
    expect(handler).toHaveBeenCalled();
    expect(sessionStorage.getItem("sf.tokens")).toBeNull();
  });

  it("turns FastAPI's validation errors into one line", async () => {
    signInFor(600);
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ detail: [{ loc: ["body", "name"], msg: "Field required" }] }), { status: 422 }),
    );
    await expect(api("/v1/swarms", { body: {} })).rejects.toMatchObject({ status: 422, detail: "name: Field required" });
  });

  it("returns nothing for 204", async () => {
    signInFor(600);
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(null, { status: 204 }));
    await expect(api("/v1/swarms/x", { method: "DELETE" })).resolves.toBeUndefined();
  });
});

describe("parseSse", () => {
  it("splits messages and keeps the unfinished rest", () => {
    const { messages, rest } = parseSse(
      'event: run\ndata: {"id":"r"}\n\n: keep-alive\n\nid: 3\nevent: tool_call\ndata: {"a":\ndata: 1}\n\nid: 4\nevent: to',
    );
    expect(messages).toEqual([
      { event: "run", data: '{"id":"r"}', id: undefined },
      { event: "tool_call", data: '{"a":\n1}', id: "3" },
    ]);
    expect(rest).toBe("id: 4\nevent: to");
  });

  it("handles CRLF line ends", () => {
    expect(parseSse("event: x\r\ndata: y\r\n\r\n").messages).toEqual([{ event: "x", data: "y", id: undefined }]);
  });
});
