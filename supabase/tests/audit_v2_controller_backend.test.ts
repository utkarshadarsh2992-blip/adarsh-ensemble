import {
  assertEquals,
  assertThrows,
} from "https://deno.land/std@0.224.0/assert/mod.ts";
import { validateNewsSettingsPatch } from "../functions/_shared/newsadmin.ts";

Deno.test("audit_v2 controller News settings reject inherited object keys", () => {
  for (const key of ["constructor", "toString", "valueOf", "hasOwnProperty"]) {
    assertThrows(() => validateNewsSettingsPatch({ [key]: 5 }));
  }
  assertThrows(() => validateNewsSettingsPatch(JSON.parse('{"__proto__":5}')));
});

Deno.test("audit_v2 controller News settings retain valid allowlisted patches", () => {
  assertEquals(
    validateNewsSettingsPatch({ alerts_per_day: 0, tavily_day_cap: 1000 }),
    {
      alerts_per_day: 0,
      tavily_day_cap: 1000,
    },
  );
});
