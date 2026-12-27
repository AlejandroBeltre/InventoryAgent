import type React from "react";
import { useCallback, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import { allSupplierParts, allSuppliers } from "../api/catalog";
import { useOnline } from "../api/connectivity";
import type { SupplierPart, Unit } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { canEditData } from "../auth/roles";
import { DataTable } from "../components/DataTable";
import { Dialog } from "../components/Dialog";
import { Icon } from "../components/Icon";
import { useToast } from "../components/toastContext";
import { useLanguage } from "../i18n/useLanguage";
import { LoadFailedBanner, LoadingState } from "../shell/States";
import { withCurrent, type ItemChoice, type NamedChoice } from "./choices";
import { partColumns, partName } from "./partColumns";
import { PartFields, usePartForm } from "./PartForm";
import { RecordFormBody, useLeave } from "./RecordScreen";
import { useLoad } from "./useLoad";
import { useOnScreen } from "./useOnScreen";
import { usePartButtons } from "./usePartButtons";

interface ItemPartsProps {
  item: ItemChoice;
  units: Unit[];
}

/** Who sells this item, under the item form: add, edit, deactivate and reactivate (flows.md S2-08 Items). */
export function ItemParts({ item, units }: ItemPartsProps): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const { state } = useAuth();
  const online = useOnline();
  const toast = useToast();
  const canEdit = canEditData(state.user?.role ?? null);
  const { data, error, loading, reload } = useLoad(
    useCallback(
      (signal: AbortSignal) =>
        Promise.all([
          allSupplierParts({ item: item.id, ordering: ["supplier_name"] }, signal),
          // Only for the dialog. New parts are refused on an inactive supplier, so those are not offered.
          canEdit ? allSuppliers({ is_active: true }, signal) : [],
        ]),
      [item.id, canEdit],
    ),
  );
  const { button, feedback } = usePartButtons(reload);
  const [editing, setEditing] = useState<SupplierPart | "new" | null>(null);
  const columns = useMemo(() => partColumns(t, language, ["supplier", "moq", "pack", "lead_time", "unit_cost", "status"]), [t, language]);

  const table = (): React.JSX.Element => {
    if (error !== null) {
      return <LoadFailedBanner error={error} onRetry={reload} />;
    }
    if (data === null) {
      return <LoadingState />;
    }
    const [parts] = data;
    const edit = t("common.edit");
    return (
      <>
        {parts.length === 0 ? (
          <p>{t(canEdit ? "items.parts_empty" : "common.empty_read_only")}</p>
        ) : (
          <DataTable
            caption={t("items.parts_title")}
            columns={columns}
            rows={parts}
            rowKey={(part) => part.id}
            actions={
              canEdit
                ? (part) => (
                    <>
                      <button type="button" className="btn btn-icon btn-quiet" aria-label={`${edit}: ${partName(part)}`} title={edit} onClick={() => { setEditing(part); }}>
                        <Icon name="edit" />
                      </button>
                      {button(part)}
                    </>
                  )
                : undefined
            }
            busy={loading}
          />
        )}
        {canEdit ? (
          <div className="actions">
            <button
              type="button"
              className="btn"
              aria-disabled={online ? undefined : true}
              onClick={() => {
                if (online) {
                  setEditing("new");
                }
              }}
            >
              <Icon name="add" />
              {t("parts.add")}
            </button>
          </div>
        ) : null}
      </>
    );
  };

  return (
    <section className="below" aria-labelledby="parts-title">
      <h2 id="parts-title">{t("items.parts_title")}</h2>
      {feedback}
      {table()}
      {/* Not part of the table: a table that fails to reload must not take the open form away. */}
      {editing === null || data === null ? null : (
        <PartDialog
          part={editing === "new" ? null : editing}
          item={item}
          suppliers={data[1]}
          units={units}
          onClose={() => { setEditing(null); }}
          onSaved={() => {
            toast("common.saved");
            reload();
          }}
        />
      )}
    </section>
  );
}

interface PartDialogProps {
  part: SupplierPart | null;
  item: ItemChoice;
  suppliers: NamedChoice[];
  units: Unit[];
  onClose: () => void;
  /** Also when the dialog is gone by then. */
  onSaved: () => void;
}

function PartDialog({ part, item, suppliers, units, onClose, onSaved }: PartDialogProps): React.JSX.Element {
  const { t } = useTranslation();
  const onScreen = useOnScreen();
  const form = usePartForm({
    part,
    item,
    idPrefix: "part",
    onSaved: () => {
      onSaved();
      if (onScreen.current) {
        onClose(); // a late answer must not close the dialog opened after this one (S2-08 review G1)
      }
    },
  });
  const { leave, question } = useLeave(form, onClose);
  const options = withCurrent(suppliers, part === null ? null : { id: part.supplier, name: part.supplier_name });
  return (
    <>
      <Dialog titleId="part-dialog-title" onClose={leave}>
        <h2 id="part-dialog-title">{t(part === null ? "parts.new_title" : "parts.edit_title")}</h2>
        <RecordFormBody form={form} onCancel={leave}>
          {(disabled) => <PartFields form={form} items={[item]} suppliers={options} units={units} disabled={disabled} supplierFixed={part !== null} itemFixed />}
        </RecordFormBody>
      </Dialog>
      {question}
    </>
  );
}
