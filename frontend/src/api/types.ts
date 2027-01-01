// Names for the shapes the app uses. Every one comes from schema.d.ts, which is generated from
// backend/openapi.yaml (`npm run generate:api`; src/api/schema.test.ts fails when it is stale).
// Never write a request or response shape by hand here: change the backend and regenerate.

import type { components } from "./schema";

type Schemas = components["schemas"];

export type Role = Schemas["RoleEnum"];
export type DenialReason = Schemas["DenialReasonEnum"];
export type Locale = Schemas["LocaleEnum"];
export type TenantSummary = Schemas["TenantSummary"];
export type CurrencyCode = NonNullable<TenantSummary["currency_code"]>;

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
/** A row of the item list: the item and its forecast in the last completed run. */
export type ItemRow = Required<Schemas["ItemRow"]>;
export type Supplier = Required<Schemas["Supplier"]>;
export type ItemPatch = Schemas["PatchedItemRequest"];
export type ItemCreate = Schemas["ItemRequest"];
export type SupplierPatch = Schemas["PatchedSupplierRequest"];
export type SupplierCreate = Schemas["SupplierRequest"];
export type StockUnitCode = Schemas["StockUnitEnum"];
export type NetContentUnitCode = Schemas["NetContentUnitEnum"];
export type PackUnitCode = Schemas["PackUnitEnum"];
export type Unit = Schemas["Unit"];
export type SupplierPart = Required<Schemas["SupplierPart"]>;
export type SupplierPartCreate = Schemas["SupplierPartRequest"];
export type SupplierPartPatch = Schemas["PatchedSupplierPartRequest"];
export type Location = Schemas["Location"];

export type Sale = Required<Schemas["Sale"]>;
export type SaleCreate = Schemas["SaleRequest"];
export type SalePatch = Schemas["PatchedSaleRequest"];
export type Purchase = Required<Schemas["Purchase"]>;
export type PurchaseCreate = Schemas["PurchaseRequest"];
export type PurchasePatch = Schemas["PatchedPurchaseRequest"];
export type StockCount = Required<Schemas["StockRecord"]>;
export type StockCountCreate = Schemas["StockRecordRequest"];
export type StockCountPatch = Schemas["PatchedStockRecordRequest"];
export type StockAdjustment = Required<Schemas["StockAdjustment"]>;
export type StockAdjustmentCreate = Schemas["StockAdjustmentRequest"];
export type StockAdjustmentPatch = Schemas["PatchedStockAdjustmentRequest"];
export type Stockout = Required<Schemas["StockoutPeriod"]>;
export type StockoutCreate = Schemas["StockoutPeriodRequest"];
export type StockoutPatch = Schemas["PatchedStockoutPeriodRequest"];
export type StockOverviewRow = Required<Schemas["StockOverview"]>;

/** What the last completed run says about an item, short enough for a list. */
export type ItemForecast = Schemas["ItemForecast"];
export type ForecastRun = Schemas["ForecastRun"];
export type ForecastDetail = Schemas["ForecastDetail"];
export type ForecastPeriod = Schemas["ForecastPeriod"];
export type ForecastHistoryWeek = Schemas["ForecastHistoryWeek"];
export type TierReport = Schemas["TierReport"];

export type ProposalRun = Schemas["ProposalRun"];
export type Proposal = Schemas["Proposal"];
export type EarlierHighRisk = Schemas["EarlierHighRisk"];
export type ProposalDetail = Schemas["ProposalDetail"];
export type ProposalLine = Schemas["ProposalLine"];
export type ItemPlan = Schemas["ItemPlan"];
export type RiskCheck = Schemas["RiskCheck"];
export type RejectRequest = Schemas["RejectRequest"];
export type ApproveRequest = Schemas["ApproveRequest"];
export type CancelRequest = Schemas["CancelRequest"];
export type EditRequest = Schemas["EditRequest"];
export type RemovedLine = Schemas["RemovedLine"];
export type MarkOrderedRequest = Schemas["MarkOrderedRequest"];
export type RecentCancellation = Schemas["RecentCancellation"];

export type CountSource = Schemas["SourceEnum"];
export type AdjustmentReason = Schemas["ReasonEnum"];

export type ImportEntity = Schemas["EntityEnum"];
export type ImportStatus = Schemas["ImportStatusEnum"];
export type ImportJob = Schemas["ImportJob"];
export type ImportJobDetail = Schemas["ImportJobDetail"];
export type ImportRowError = Schemas["ImportRowError"];
export type ImportOptions = Schemas["ImportOptions"];
export type ImportColumn = Schemas["ImportColumn"];
export type ImportPreviewRow = Schemas["ImportPreviewRow"];

export interface Page<T> {
  count: number;
  results: T[];
}
