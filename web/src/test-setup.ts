import "@testing-library/jest-dom/vitest";
import { configure } from "@testing-library/react";

// The interface lives under /app/ (vite.config.ts base); Vitest runs at "/".
vi.stubEnv("BASE_URL", "/app/");

// findBy*/waitFor give up after 1 s by default. On a busy CI runner a page
// that loads several things after a click (the run page after "Run now")
// can take longer, so wait up to 5 s; a fast pass is just as fast.
configure({ asyncUtilTimeout: 5000 });
