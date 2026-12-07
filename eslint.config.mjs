import js from "@eslint/js";
import globals from "globals";

export default [
  js.configs.recommended,
  {
    files: ["app/static/dashboard_modules/**/*.js"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "module",
      globals: {
        ...globals.browser,
      },
    },
    rules: {
      "no-unused-vars": [
        "error",
        {
          argsIgnorePattern: "^_",
          caughtErrorsIgnorePattern: "^_",
          varsIgnorePattern: "^_",
        },
      ],
      "no-empty": ["error", { allowEmptyCatch: true }],
      "no-restricted-globals": [
        "error",
        {
          name: "fetch",
          message: "Use apiFetch/apiJson from ./api.js instead of raw fetch().",
        },
      ],
    },
  },
  {
    files: ["app/static/dashboard_modules/api.js"],
    rules: {
      "no-restricted-globals": "off",
    },
  },
];
