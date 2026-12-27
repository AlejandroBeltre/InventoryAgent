import type React from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { useOnline } from "../api/connectivity";
import { isApiError } from "../api/errors";
import { listMembers, type MemberOrdering, type MemberQuery } from "../api/members";
import { fetchMfaStatus } from "../api/mfa";
import type { IssuedLink, Member } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { ErrorBanner } from "../components/Banner";
import { DataTable, type Column, type SortDirection } from "../components/DataTable";
import { SelectField } from "../components/Field";
import { Icon } from "../components/Icon";
import { Pager } from "../components/Pager";
import { StepUpDialog } from "../components/StepUpDialog";
import { useFailure } from "../components/useFailure";
import { usePageTitle } from "../components/usePageTitle";
import { SearchField } from "../data/SearchField";
import { useListParams, type ListSpec } from "../data/useListParams";
import { useLoad } from "../data/useLoad";
import { formatDateTime } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { SECURITY_PATH } from "../pages/AccountSecurityPage";
import { ForbiddenState, LoadFailedBanner, LoadingState } from "../shell/States";
import { IssuedLinkDialog, MemberActionDialog, type MemberAction } from "./MemberDialogs";

const ORDERINGS: Readonly<Record<string, Readonly<Record<SortDirection, MemberOrdering>>>> = {
  email: { asc: "email", desc: "-email" },
  role: { asc: "role", desc: "-role" },
  two_step: { asc: "two_step", desc: "-two_step" }, // ascending shows who needs action first
};
const STATUSES = ["on", "off", "pending", "missing"] as const;
const LIST: ListSpec = { sortKeys: Object.keys(ORDERINGS), defaultDirection: "asc", filters: [{ name: "status", values: STATUSES }] };
/** The state filters are about people who can sign in; an inactive member has nothing to set up. */
const STATUS_QUERY: Record<(typeof STATUSES)[number], MemberQuery> = {
  on: { two_step: "on", is_active: true },
  off: { two_step: "off", is_active: true },
  pending: { two_step: "pending", is_active: true },
  missing: { two_step_missing: true },
};

/** What the administrator is doing: prove it is them, confirm with the password, hand over the link. */
type Doing = { id: number; action: MemberAction; member: Member } & ({ step: "stepup" | "confirm" } | { step: "issued"; link: IssuedLink });

/** Team verification (team.html): who uses two-step verification, one-time links and resets. */
export function TeamPage(): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const { state } = useAuth();
  const online = useOnline();
  usePageTitle("team.title");

  const { params, update } = useListParams(LIST);
  const { search, filters, sort, page, pageSize } = params;
  const status = STATUSES.find((value) => value === filters["status"]) ?? "";
  const ordering = ORDERINGS[sort.key]?.[sort.direction];
  if (ordering === undefined) {
    throw new Error(`No ordering for column ${sort.key}`);
  }
  const { data, error, loading, reload } = useLoad(
    useCallback(
      (signal: AbortSignal) =>
        listMembers({ search: search === "" ? undefined : search, ...(status === "" ? {} : STATUS_QUERY[status]), ordering: [ordering], page, page_size: pageSize }, signal),
      [search, status, ordering, page, pageSize],
    ),
  );
  // The list got shorter than the page in the URL.
  const pageGone = page > 1 && isApiError(error) && error.code === "invalid_page";
  useEffect(() => {
    if (pageGone) {
      update({ page: 1 });
    }
  }, [pageGone, update]);

  const onSearch = useCallback(
    (next: string): void => {
      update({ search: next });
    },
    [update],
  );
  const [cleared, setCleared] = useState(0);
  useEffect(() => {
    if (cleared > 0) {
      document.getElementById("filter-search")?.focus();
    }
  }, [cleared]);

  const [doing, setDoing] = useState<Doing | null>(null);
  const lastId = useRef(0);
  const [starting, setStarting] = useState(false);
  const failure = useFailure();
  const start = async (action: MemberAction, member: Member): Promise<void> => {
    if (starting || !online) {
      return;
    }
    failure.clear();
    setStarting(true);
    try {
      // A recent proof still counts, so a second action does not ask again. The server decides:
      // it answers step_up_required if the proof ran out in between.
      const { step_up: proof } = await fetchMfaStatus();
      lastId.current += 1;
      setDoing({ id: lastId.current, step: proof.fresh ? "confirm" : "stepup", action, member });
    } catch (problem) {
      failure.set(problem);
    } finally {
      setStarting(false);
    }
  };
  const close = (): void => {
    setDoing(null);
  };
  /** Move on only if `from` is still what is open: a late answer to a cancelled action changes nothing. */
  const advance = (from: Doing, next: Doing): void => {
    setDoing((current) => (current?.id === from.id ? next : current));
  };

  const columns = useMemo<Column<Member>[]>(
    () => [
      {
        key: "email",
        label: "team.col_member",
        sortable: true,
        cell: (member) => (
          <>
            {member.email} {member.is_self ? <span className="badge badge-neutral">{t("team.you")}</span> : null}
          </>
        ),
      },
      { key: "role", label: "team.col_role", sortable: true, cell: (member) => t(`role.${member.role}`) },
      {
        key: "two_step",
        label: "team.col_status",
        sortable: true,
        cell: (member) => (
          <>
            <TwoStepBadge member={member} />
            {member.link_expires_at === null ? null : <span className="sub">{t("team.link_active", { date: formatDateTime(member.link_expires_at, language) })}</span>}
          </>
        ),
      },
    ],
    [t, language],
  );

  const actions = (member: Member): React.ReactNode => {
    if (member.is_self) {
      return (
        <span className="sub">
          {t("team.own_account")} <Link to={SECURITY_PATH}>{t("security.title")}</Link>
        </span>
      );
    }
    if (!member.is_active) {
      return null;
    }
    const action: MemberAction = member.two_step === "on" ? "reset" : "link";
    const label = t(action === "reset" ? "team.reset" : "team.create_link");
    return (
      <button type="button" className="btn" aria-label={`${label}: ${member.email}`} aria-disabled={online && !starting ? undefined : true} onClick={() => void start(action, member)}>
        <Icon name={action === "reset" ? "lock_reset" : "link"} />
        {label}
      </button>
    );
  };

  if (isApiError(error) && error.status === 403) {
    return <ForbiddenState />;
  }

  const results = (): React.JSX.Element => {
    if (error !== null && !pageGone) {
      return <LoadFailedBanner error={error} onRetry={reload} />;
    }
    if (data === null) {
      return <LoadingState />;
    }
    if (data.count === 0) {
      return <p role="status">{t("common.no_results")}</p>;
    }
    return (
      <>
        <p role="status" className="muted">
          {t("common.results", { count: data.count })}
        </p>
        <DataTable
          caption={t("team.title")}
          columns={columns}
          rows={data.results}
          rowKey={(member) => member.id}
          sort={sort}
          onSort={(next) => {
            update({ sort: next });
          }}
          actions={actions}
          busy={loading}
        />
        <Pager
          page={page}
          pages={Math.max(1, Math.ceil(data.count / pageSize))}
          pageSize={pageSize}
          onPage={(next) => {
            update({ page: next });
          }}
          onPageSize={(next) => {
            update({ pageSize: next });
          }}
        />
      </>
    );
  };

  // Behind the session-expired dialog nothing of this stays readable. It comes back after the same
  // person signs in again; for anyone else the whole page starts over (RequireTenant in routes.tsx).
  const open = state.sessionExpired ? null : doing;

  return (
    <>
      <div className="pagehead">
        <h1>{t("team.title")}</h1>
      </div>
      <p>{t("team.intro")}</p>
      {failure.error === null ? null : <ErrorBanner error={failure.error} />}
      <div className="toolbar">
        <SearchField key={cleared} id="filter-search" value={search} placeholder={t("team.search_placeholder")} onSearch={onSearch} />
        <SelectField
          id="filter-status"
          label={t("team.col_status")}
          value={status}
          emptyLabel={t("common.all")}
          options={[
            { value: "on", label: t("security.status_on") },
            { value: "off", label: t("security.status_off") },
            { value: "pending", label: t("security.status_pending") },
            { value: "missing", label: t("team.required") },
          ]}
          onChange={(next) => {
            update({ filters: { status: next } });
          }}
        />
        {search !== "" || status !== "" ? (
          <div className="field">
            <button
              type="button"
              className="btn"
              onClick={() => {
                update({ search: "", filters: {} });
                setCleared((count) => count + 1);
              }}
            >
              <Icon name="filter_alt_off" />
              {t("common.clear_filters")}
            </button>
          </div>
        ) : null}
      </div>
      {results()}
      {open?.step === "stepup" ? (
        <StepUpDialog
          key={open.id}
          onVerified={() => {
            advance(open, { ...open, step: "confirm" });
          }}
          onClose={close}
        />
      ) : null}
      {open?.step === "confirm" ? (
        <MemberActionDialog
          key={open.id}
          action={open.action}
          member={open.member}
          onIssued={(link) => {
            advance(open, { ...open, step: "issued", link });
            reload();
          }}
          onStepUp={() => {
            advance(open, { ...open, step: "stepup" });
          }}
          onStale={reload}
          onClose={close}
        />
      ) : null}
      {open?.step === "issued" ? <IssuedLinkDialog key={open.id} action={open.action} member={open.member} link={open.link} onClose={close} /> : null}
    </>
  );
}

function TwoStepBadge({ member }: { member: Member }): React.JSX.Element {
  const { t } = useTranslation();
  if (!member.is_active) {
    return <span className="badge badge-neutral">{t("common.inactive")}</span>;
  }
  if (member.two_step === "on") {
    return <span className="badge badge-success">{t("security.status_on")}</span>;
  }
  if (member.two_step === "pending") {
    return <span className="badge badge-warning">{t("security.status_pending")}</span>;
  }
  if (member.two_step_required) {
    return (
      <span className="badge badge-warning">
        <Icon name="warning" />
        {t("team.required")}
      </span>
    );
  }
  return <span className="badge badge-neutral">{t("security.status_off")}</span>;
}
