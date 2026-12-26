import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

import openapiTS, { astToString, COMMENT_HEADER } from "openapi-typescript";
import { expect, test } from "vitest";

const schemaFile = resolve(process.cwd(), "..", "backend", "openapi.yaml");

test("schema.d.ts matches backend/openapi.yaml (run `npm run generate:api` when this fails)", async () => {
  if (!existsSync(schemaFile)) {
    // Only the web container has the frontend alone. CI checks out everything and must compare.
    expect(process.env["CI"], "backend/openapi.yaml is missing in CI").toBeUndefined();
    return;
  }
  const generated = COMMENT_HEADER + astToString(await openapiTS(pathToFileURL(schemaFile)));
  const committed = readFileSync(resolve(process.cwd(), "src/api/schema.d.ts"), "utf8");
  expect(committed.trim()).toBe(generated.trim());
}, 30_000);
