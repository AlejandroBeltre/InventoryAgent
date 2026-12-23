import type { TFunction } from "i18next";

import { ApiError } from "../api/errors";
import { passwordProblems, passwordProblemText } from "../i18n/errorText";

/** Server answer to a new password: the list of rules it broke, each as design copy where it exists. */
export function newPasswordMessages(t: TFunction, error: unknown): string[] | null {
  const problems = passwordProblems(error);
  if (problems === null || problems.length === 0) {
    return null;
  }
  return problems.map((problem) => passwordProblemText(t, problem).text);
}

/** Codes that belong to the "current password" field. */
export function isCurrentPasswordError(error: unknown): boolean {
  return error instanceof ApiError && error.code === "current_password_incorrect";
}
