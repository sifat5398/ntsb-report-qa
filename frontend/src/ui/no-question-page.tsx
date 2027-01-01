import type { ReactNode } from "react";

/**
 * Takes the place of question-page.tsx in a recorded build (next.config.ts), so the code that
 * calls the backend is not in the files at all. The page never shows it.
 */
export const QuestionPage: (props: { examples?: ReactNode }) => ReactNode = () => null;
