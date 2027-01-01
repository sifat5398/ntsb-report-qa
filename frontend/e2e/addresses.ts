/** Own ports, so the tests never touch a dev server, the real API (8000) or `npm run fake` (8001). */
export const PAGE = "http://localhost:3100";
export const API = "http://localhost:8101"; // the same address as in "build:e2e" in package.json
