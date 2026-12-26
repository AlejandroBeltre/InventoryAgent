import type React from "react";
import { useCallback, useMemo } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { listItems, listUnits, updateItem, type ItemOrdering, type ItemQuery } from "../api/catalog";
import type { Item } from "../api/types";
import type { Column } from "../components/DataTable";
import { Icon } from "../components/Icon";
import { ALL_KINDS, netContentText, unitGroups, unitName } from "../i18n/units";
import { useLanguage } from "../i18n/useLanguage";
import { LoadFailedBanner } from "../shell/States";
import { ListScreen, StatusPill, type ListQuery } from "./ListScreen";
import { useLoad } from "./useLoad";

const ORDERINGS = {
  sku: { asc: "sku", desc: "-sku" },
  name: { asc: "name", desc: "-name" },
  stock_unit: { asc: "stock_unit", desc: "-stock_unit" },
  status: { asc: "-is_active", desc: "is_active" }, // ascending shows the active ones first
} as const satisfies Record<string, Record<"asc" | "desc", ItemOrdering>>;

const load = ({ unit, ...query }: ListQuery<ItemOrdering>, signal: AbortSignal): ReturnType<typeof listItems> =>
  // A unit code typed into the URL is the server's to refuse (400 invalid_filter), not ours to drop.
  listItems({ ...query, stock_unit: unit as ItemQuery["stock_unit"] }, signal);

const setActive = (id: number, active: boolean): Promise<Item> => updateItem(id, { is_active: active });

export function ItemsPage(): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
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
      path="/items"
      copy={{
        title: "items.title",
        create: "items.new",
        searchPlaceholder: "items.search_placeholder",
        emptyTitle: "items.empty_title",
        emptyBody: "items.empty_body",
        deactivateTitle: "items.deactivate_title",
        deactivateBody: "items.deactivate_body",
      }}
      columns={columns}
      orderings={ORDERINGS}
      load={load}
      setActive={setActive}
      unitFilter={units.data === null ? undefined : { label: t("field.stock_unit"), groups: unitGroups(t, units.data, ALL_KINDS) }}
      notice={units.error === null ? null : <LoadFailedBanner error={units.error} onRetry={units.reload} />}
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
