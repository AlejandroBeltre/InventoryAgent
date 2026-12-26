// Names for the shapes the app uses. Every one comes from schema.d.ts, which is generated from
// backend/openapi.yaml (`npm run generate:api`; src/api/schema.test.ts fails when it is stale).
// Never write a request or response shape by hand here: change the backend and regenerate.

import type { components } from "./schema";

type Schemas = components["schemas"];

export type Role = Schemas["RoleEnum"];
export type DenialReason = Schemas["DenialReasonEnum"];
export type Locale = Schemas["LocaleEnum"];
export type TenantSummary = Schemas["TenantSummary"];

/** GET /api/auth/me/ and the `user` member of a login or refresh response. */
export type CurrentUser = Schemas["CurrentUser"];

/** Login, refresh and MFA verify carry `user`; password change does not. */
export type TokenResponse = Schemas["Token"] & Partial<Pick<Schemas["TokenWithUser"], "user">>;

/** Extra members of the 401 body for `mfa_required` and `mfa_enrollment_required`. */
export type MfaChallengeBody = Required<Pick<Schemas["Error"], "challenge" | "expires_in">>;

/** One entry of `errors` in a `password_invalid` response. */
export type PasswordProblem = Schemas["ErrorItem"];

export type LoginRequest = Schemas["LoginRequest"];
export type PasswordChangeRequest = Schemas["PasswordChangeRequest"];
export type PasswordResetConfirmRequest = Schemas["PasswordResetConfirmRequest"];
export type MfaVerifyRequest = Schemas["MfaVerifyRequest"];
export type MfaStatus = Schemas["MfaStatus"];
export type MfaEnrolBeginRequest = Schemas["MfaEnrolBeginRequest"];
/** A setup or a replacement waiting for a code from the new authenticator. */
export type MfaPending = Schemas["MfaEnrolBeginResponse"];
export type MfaEnrolConfirmResponse = Schemas["MfaEnrolConfirmResponse"];

// The schema marks response fields with a model default as optional because the request may leave
// them out. The serializers always send every field, so a row read from the API has all of them.
export type Member = Required<Schemas["Member"]>;
export type IssuedLink = Schemas["MfaEnrolmentLink"];
export type Item = Required<Schemas["Item"]>;
export type Supplier = Required<Schemas["Supplier"]>;
export type ItemPatch = Schemas["PatchedItemRequest"];
export type ItemCreate = Schemas["ItemRequest"];
export type SupplierPatch = Schemas["PatchedSupplierRequest"];
export type SupplierCreate = Schemas["SupplierRequest"];
export type StockUnitCode = Schemas["StockUnitEnum"];
export type NetContentUnitCode = Schemas["NetContentUnitEnum"];
export type Unit = Schemas["Unit"];

export interface Page<T> {
  count: number;
  results: T[];
}
