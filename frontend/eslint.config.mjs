import reactHooks from "eslint-plugin-react-hooks";
import tseslint from "typescript-eslint";

const HTML = "Show text as plain text. Raw HTML from an answer or a file could run code (D-035).";

export default tseslint.config(
  { ignores: [".next/", "out/", "next-env.d.ts"] },
  {
    // Comments such as "eslint-disable" do nothing in this project.
    linterOptions: { noInlineConfig: true, reportUnusedDisableDirectives: "off" },
  },
  tseslint.configs.recommended,
  {
    files: ["**/*.{ts,tsx}"],
    extends: [tseslint.configs.recommendedTypeChecked],
    languageOptions: { parserOptions: { projectService: true, tsconfigRootDir: import.meta.dirname } },
  },
  {
    files: ["**/*.{ts,tsx}"],
    plugins: { "react-hooks": reactHooks },
    rules: {
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/exhaustive-deps": "error",
      "no-eval": "error",
      "no-implied-eval": "off", // the typed version of this rule is on
      "no-new-func": "error",
      "no-script-url": "error",
      "no-restricted-syntax": [
        "error",
        { selector: "JSXAttribute[name.name='dangerouslySetInnerHTML']", message: HTML },
        { selector: "Property[key.name='dangerouslySetInnerHTML']", message: HTML },
        { selector: "Property[key.value='dangerouslySetInnerHTML']", message: HTML },
        { selector: "MemberExpression[property.name=/^(inner|outer)HTML$/]", message: HTML },
        { selector: "MemberExpression[property.value=/^(inner|outer)HTML$/]", message: HTML },
        { selector: "MemberExpression[property.name='insertAdjacentHTML']", message: HTML },
      ],
    },
  },
);
