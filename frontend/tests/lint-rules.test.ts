/** The security lint rules work, and a comment cannot switch them off (D-035). */
import { ESLint } from "eslint";
import { expect, test } from "vitest";

const eslint = new ESLint();
// The rules use types, so the text is checked under the name of a real file.
const lint = async (code: string) =>
  (await eslint.lintText(code, { filePath: "src/app/page.tsx" }))[0]?.messages.map((m) => m.ruleId);

const HTML = 'export const A = () => <p dangerouslySetInnerHTML={{ __html: "x" }} />;';

test.each([
  [HTML, "no-restricted-syntax"],
  ['export const p = { dangerouslySetInnerHTML: { __html: "x" } };', "no-restricted-syntax"],
  ['export const p = { "dangerouslySetInnerHTML": { __html: "x" } };', "no-restricted-syntax"],
  ['document.body.innerHTML = "x";', "no-restricted-syntax"],
  ['document.body["innerHTML"] = "x";', "no-restricted-syntax"],
  ['document.body.insertAdjacentHTML("beforeend", "x");', "no-restricted-syntax"],
  ['eval("1");', "no-eval"],
  ['new Function("return 1");', "no-new-func"],
  ['setTimeout("x()", 1);', "@typescript-eslint/no-implied-eval"],
])("forbidden: %s", async (code, rule) => {
  expect(await lint(code)).toContain(rule);
});

test.each([
  `/* eslint-disable */\n${HTML}`,
  `/* eslint-disable no-restricted-syntax */\n${HTML}`,
  `/* eslint no-restricted-syntax: "off" */\n${HTML}`,
  `// eslint-disable-next-line\n${HTML}`,
  `${HTML} // eslint-disable-line no-restricted-syntax`,
])("a comment does not switch the rule off: %s", async (code) => {
  expect(await lint(code)).toContain("no-restricted-syntax");
});

test("normal code passes", async () => {
  expect(await lint("export const A = ({ t }: { t: string }) => <p>{t}</p>;")).toEqual([]);
});
