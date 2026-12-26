import type React from "react";
import { Navigate, Outlet, Route, Routes, useLocation } from "react-router";

import { useAuth } from "./auth/AuthContext";
import { canEditData, navItemFor } from "./auth/roles";
import { ItemPage, NewItemPage } from "./data/ItemPage";
import { ItemsPage } from "./data/ItemsPage";
import { NewSupplierPage, SupplierPage } from "./data/SupplierPage";
import { SuppliersPage } from "./data/SuppliersPage";
import { ChangePasswordPage } from "./pages/ChangePasswordPage";
import { ForgotPasswordPage } from "./pages/ForgotPasswordPage";
import { LoginPage } from "./pages/LoginPage";
import { NoOrganisationPage } from "./pages/NoOrganisationPage";
import { ResetPasswordPage } from "./pages/ResetPasswordPage";
import { AppShell } from "./shell/AppShell";
import { AuthLayout } from "./shell/AuthLayout";
import { ComingSoonState, ErrorState, ForbiddenState, LoadingState, NotFoundState } from "./shell/States";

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

function Placeholder({ id }: { id: "sales" | "purchases" | "stock" | "import" }): React.JSX.Element {
  const item = navItemFor(id);
  return <ComingSoonState titleKey={item.labelKey} />;
}

/** Import is for admin and buyer. Any other role opening the URL gets Forbidden, not a hidden page. */
function ImportRoute(): React.JSX.Element {
  const { state } = useAuth();
  return canEditData(state.user?.role ?? null) ? <Placeholder id="import" /> : <ForbiddenState />;
}

export function AppRoutes(): React.JSX.Element {
  return (
    <Routes>
      <Route path="/login" element={<PublicPage><LoginPage /></PublicPage>} />
      <Route path="/forgot-password" element={<PublicPage><ForgotPasswordPage /></PublicPage>} />
      <Route path="/reset-password" element={<PublicPage><ResetPasswordPage /></PublicPage>} />
      <Route element={<RequireAuth />}>
        <Route path="/change-password" element={<AuthLayout><ChangePasswordPage /></AuthLayout>} />
        <Route path="/no-organisation" element={<RequireNoTenant />} />
        <Route element={<RequireTenant />}>
          <Route index element={<Navigate to="/items" replace />} />
          <Route path="/items" element={<ItemsPage />} />
          <Route path="/items/new" element={<NewItemPage />} />
          <Route path="/items/:id" element={<ItemPage />} />
          <Route path="/suppliers" element={<SuppliersPage />} />
          <Route path="/suppliers/new" element={<NewSupplierPage />} />
          <Route path="/suppliers/:id" element={<SupplierPage />} />
          <Route path="/sales" element={<Placeholder id="sales" />} />
          <Route path="/purchases" element={<Placeholder id="purchases" />} />
          <Route path="/stock" element={<Placeholder id="stock" />} />
          <Route path="/import" element={<ImportRoute />} />
          <Route path="*" element={<NotFoundState />} />
        </Route>
      </Route>
    </Routes>
  );
}
