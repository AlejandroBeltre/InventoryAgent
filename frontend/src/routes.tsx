import type React from "react";
import { Navigate, Outlet, Route, Routes, useLocation } from "react-router";

import { useAuth } from "./auth/AuthContext";
import { canEditData, canManageUsers, TEAM_NAV } from "./auth/roles";
import { ItemPage, NewItemPage } from "./data/ItemPage";
import { ItemsPage } from "./data/ItemsPage";
import { NewPartPage, PartPage } from "./data/PartPage";
import { PartsPage } from "./data/PartsPage";
import { NewPurchasePage, PurchasePage } from "./data/PurchasePage";
import { PurchasesPage } from "./data/PurchasesPage";
import { NewSalePage, SalePage, SalesPage } from "./data/SalePages";
import { StockPage } from "./data/StockPage";
import { AdjustmentPage, CountPage, NewAdjustmentPage, NewCountPage, NewStockoutPage, StockoutPage } from "./data/StockRecordPages";
import { NewSupplierPage, SupplierPage } from "./data/SupplierPage";
import { SuppliersPage } from "./data/SuppliersPage";
import { ForecastPage } from "./forecasts/ForecastPage";
import { ImportPage } from "./imports/ImportPage";
import { AccountSecurityPage, SECURITY_PATH, SecurityReplacePage, SecuritySetupPage } from "./pages/AccountSecurityPage";
import { ChangePasswordPage } from "./pages/ChangePasswordPage";
import { ForgotPasswordPage } from "./pages/ForgotPasswordPage";
import { LoginPage } from "./pages/LoginPage";
import { MfaSetupPage } from "./pages/MfaSetupPage";
import { NoOrganisationPage } from "./pages/NoOrganisationPage";
import { ResetPasswordPage } from "./pages/ResetPasswordPage";
import { ProposalPage } from "./proposals/ProposalPage";
import { ProposalsPage } from "./proposals/ProposalsPage";
import { TeamPage } from "./team/TeamPage";
import { ToastProvider } from "./components/Toast";
import { MFA_SETUP_PATH } from "./mfa/linkToken";
import { AppShell } from "./shell/AppShell";
import { AuthLayout } from "./shell/AuthLayout";
import { ErrorState, ForbiddenState, LoadingState, NotFoundState } from "./shell/States";

/** Signed-in users only. Not signed in: login, remembering where the user was going. */
function RequireAuth(): React.JSX.Element {
  const { state, retryBoot } = useAuth();
  const location = useLocation();
  if (state.status === "booting") {
    return (
      <AuthLayout>
        <LoadingState />
      </AuthLayout>
    );
  }
  if (state.status === "boot_failed") {
    return (
      <AuthLayout>
        <ErrorState error={state.bootError} onRetry={retryBoot} />
      </AuthLayout>
    );
  }
  if (state.status === "anonymous") {
    const from = state.notice?.kind === "logged_out" ? undefined : { pathname: location.pathname, search: location.search };
    return <Navigate to="/login" replace state={from === undefined ? null : { from }} />;
  }
  return <Outlet />;
}

/** The data area needs an active organisation; without one the only place is the no-organisation page. */
function RequireTenant(): React.JSX.Element {
  const { state } = useAuth();
  if (state.status === "no_tenant") {
    return <Navigate to="/no-organisation" replace />;
  }
  // The key drops every list, form and toast when the user or the organisation changes, so nothing
  // of one is ever shown to, or saved by, the next (S2-08 review F5).
  return <AppShell key={`${String(state.user?.id)}:${String(state.user?.tenant?.id)}`} />;
}

function RequireNoTenant(): React.JSX.Element {
  const { state } = useAuth();
  if (state.status === "active") {
    return <Navigate to="/" replace />;
  }
  return (
    <AuthLayout>
      <NoOrganisationPage />
    </AuthLayout>
  );
}

/** A setup page in the wide sign-in card. The toast says "Copied". */
function SetupPage({ children }: { children: React.ReactNode }): React.JSX.Element {
  return (
    <AuthLayout wide>
      <ToastProvider>{children}</ToastProvider>
    </AuthLayout>
  );
}

/** Setup pages of a signed-in member: like the data area, they need an active organisation. */
function RequireTenantSetup(): React.JSX.Element {
  const { state } = useAuth();
  if (state.status === "no_tenant") {
    return <Navigate to="/no-organisation" replace />;
  }
  return (
    <SetupPage key={`${String(state.user?.id)}:${String(state.user?.tenant?.id)}`}>
      <Outlet />
    </SetupPage>
  );
}

function PublicPage({ children }: { children: React.ReactNode }): React.JSX.Element {
  const { state, retryBoot } = useAuth();
  if (state.status === "booting") {
    return (
      <AuthLayout>
        <LoadingState />
      </AuthLayout>
    );
  }
  if (state.status === "boot_failed") {
    return (
      <AuthLayout>
        <ErrorState error={state.bootError} onRetry={retryBoot} />
      </AuthLayout>
    );
  }
  return <AuthLayout>{children}</AuthLayout>;
}

/** Import is for admin and buyer. Any other role opening the URL gets Forbidden, not a hidden page. */
function ImportRoute(): React.JSX.Element {
  const { state } = useAuth();
  return canEditData(state.user?.role ?? null) ? <ImportPage /> : <ForbiddenState />;
}

/** Administrators only, like the API behind it. */
function TeamRoute(): React.JSX.Element {
  const { state } = useAuth();
  return canManageUsers(state.user?.role ?? null) ? <TeamPage /> : <ForbiddenState />;
}

export function AppRoutes(): React.JSX.Element {
  return (
    <Routes>
      <Route path="/login" element={<PublicPage><LoginPage /></PublicPage>} />
      <Route path="/forgot-password" element={<PublicPage><ForgotPasswordPage /></PublicPage>} />
      <Route path="/reset-password" element={<PublicPage><ResetPasswordPage /></PublicPage>} />
      <Route path={MFA_SETUP_PATH} element={<SetupPage><MfaSetupPage /></SetupPage>} />
      <Route element={<RequireAuth />}>
        <Route path="/change-password" element={<AuthLayout><ChangePasswordPage /></AuthLayout>} />
        <Route path="/no-organisation" element={<RequireNoTenant />} />
        <Route element={<RequireTenantSetup />}>
          <Route path={`${SECURITY_PATH}/setup`} element={<SecuritySetupPage />} />
          <Route path={`${SECURITY_PATH}/replace`} element={<SecurityReplacePage />} />
        </Route>
        <Route element={<RequireTenant />}>
          <Route index element={<Navigate to="/items" replace />} />
          <Route path="/proposals" element={<ProposalsPage />} />
          <Route path="/proposals/:id" element={<ProposalPage />} />
          <Route path="/items" element={<ItemsPage />} />
          <Route path="/items/new" element={<NewItemPage />} />
          <Route path="/items/:id" element={<ItemPage />} />
          <Route path="/suppliers" element={<SuppliersPage />} />
          <Route path="/suppliers/new" element={<NewSupplierPage />} />
          <Route path="/suppliers/:id" element={<SupplierPage />} />
          <Route path="/supplier-parts" element={<PartsPage />} />
          <Route path="/supplier-parts/new" element={<NewPartPage />} />
          <Route path="/supplier-parts/:id" element={<PartPage />} />
          <Route path="/sales" element={<SalesPage />} />
          <Route path="/sales/new" element={<NewSalePage />} />
          <Route path="/sales/:id" element={<SalePage />} />
          <Route path="/purchases" element={<PurchasesPage />} />
          <Route path="/purchases/new" element={<NewPurchasePage />} />
          <Route path="/purchases/:id" element={<PurchasePage />} />
          <Route path="/stock" element={<StockPage />} />
          <Route path="/stock/forecasts/:id" element={<ForecastPage />} />
          <Route path="/stock/counts/new" element={<NewCountPage />} />
          <Route path="/stock/counts/:id" element={<CountPage />} />
          <Route path="/stock/adjustments/new" element={<NewAdjustmentPage />} />
          <Route path="/stock/adjustments/:id" element={<AdjustmentPage />} />
          <Route path="/stock/stockouts/new" element={<NewStockoutPage />} />
          <Route path="/stock/stockouts/:id" element={<StockoutPage />} />
          <Route path={SECURITY_PATH} element={<AccountSecurityPage />} />
          <Route path="/import" element={<ImportRoute />} />
          <Route path={TEAM_NAV.path} element={<TeamRoute />} />
          <Route path="*" element={<NotFoundState />} />
        </Route>
      </Route>
    </Routes>
  );
}
