import type React from "react";
import { useCallback, useMemo } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { listItems, listUnits, updateItem, type ItemOrdering, type ItemQuery } from "../api/catalog";
import type { Item } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { canEditData } from "../auth/roles";
import type { Column } from "../components/DataTable";
import { Icon } from "../components/Icon";
import { ALL_KINDS, netContentText, unitGroups, unitName } from "../i18n/units";
import { useLanguage } from "../i18n/useLanguage";
import { LastImportNotice } from "../imports/FailedImportBanner";
import { LoadFailedBanner } from "../shell/States";
import { ListScreen, StatusPill, type ListDefinition } from "./ListScreen";
import { isActiveOf, STATUS_FILTER, statusField } from "./statusFilter";
import { useActivation } from "./useActivation";
import { useLoad } from "./useLoad";

const LIST: ListDefinition<Item, ItemOrdering> = {
  path: "/items",
  orderings: {
    sku: { asc: "sku", desc: "-sku" },
    name: { asc: "name", desc: "-name" },
    stock_unit: { asc: "stock_unit", desc: "-stock_unit" },
    status: { asc: "-is_active", desc: "is_active" }, // ascending shows the active ones first
  },
  filters: [STATUS_FILTER, { name: "unit" }],
  // A unit code typed into the URL is the server's to refuse (400 invalid_filter), not ours to drop.
  load: ({ filters, ...query }, signal) => listItems({ ...query, is_active: isActiveOf(filters), stock_unit: filters["unit"] as ItemQuery["stock_unit"] }, signal),
};

const setActive = (id: number, active: boolean): Promise<Item> => updateItem(id, { is_active: active });

const rowName = (item: Item): string => item.name;

function useItemButtons(reload: () => void): ReturnType<typeof useActivation<Item>> {
  return useActivation<Item>({ rowName, titleKey: "items.deactivate_title", bodyKey: "items.deactivate_body", setActive, onChanged: reload });
}

export function ItemsPage(): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const { state } = useAuth();
  const units = useLoad(useCallback((signal: AbortSignal) => listUnits(signal), []));

  const columns = useMemo<Column<Item>[]>(
    () => [
      { key: "sku", label: "field.sku", sortable: true, cell: (item) => <span className="mono">{item.sku}</span> },
      { key: "name", label: "field.name", sortable: true, cell: (item) => item.name },
      { key: "stock_unit", label: "field.stock_unit", sortable: true, cell: (item) => unitName(t, item.stock_unit) },
      {
        key: "net_content",
        label: "field.net_content",
        cell: (item) => netContentText(t, language, item.net_content_quantity, item.net_content_unit) ?? "\u2014",
      },
      { key: "status", label: "field.status", sortable: true, cell: (item) => <StatusPill active={item.is_active} /> },
      {
        // The API has no tier until the forecasting engine is connected (docs/design/api-needs.md N11).
        key: "tier",
        label: "field.tier",
        cell: () => (
          <span className="badge badge-neutral">
            <Icon name="circle" />
            {t("badge.not_evaluated")}
          </span>
        ),
      },
    ],
    [t, language],
  );

  return (
    <ListScreen<Item, ItemOrdering>
      definition={LIST}
      copy={{
        title: "items.title",
        create: "items.new",
        searchPlaceholder: "items.search_placeholder",
        emptyTitle: "items.empty_title",
        emptyBody: "items.empty_body",
      }}
      columns={columns}
      rowName={rowName}
      useRowButtons={useItemButtons}
      filterFields={{
        status: statusField(t),
        unit: units.data === null ? undefined : { kind: "select", label: t("field.stock_unit"), groups: unitGroups(t, units.data, ALL_KINDS) },
      }}
      notice={
        <>
          {canEditData(state.user?.role ?? null) ? <LastImportNotice /> : null}
          {units.error === null ? null : <LoadFailedBanner error={units.error} onRetry={units.reload} />}
        </>
      }
      emptyAction={
        <Link className="btn" to="/import">
          <Icon name="upload_file" />
          {t("items.empty_cta_import")}
        </Link>
      }
      footnote={
        <p className="hint">
          {t("field.tier")}: {t("common.proposed_field")}
        </p>
      }
    />
  );
}
