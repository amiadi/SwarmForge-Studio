import "@testing-library/jest-dom/vitest";

// The interface lives under /app/ (vite.config.ts base); Vitest runs at "/".
vi.stubEnv("BASE_URL", "/app/");
