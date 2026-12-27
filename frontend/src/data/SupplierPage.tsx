import type React from "react";
import { useCallback } from "react";
import { useTranslation } from "react-i18next";
import { useParams } from "react-router";

import { createSupplier, getSupplier, updateSupplier } from "../api/catalog";
import type { Supplier, SupplierPatch } from "../api/types";
import { CheckboxField, TextField } from "../components/Field";
import { NotFoundState } from "../shell/States";
import { checkText, useRecordForm, type FieldErrors } from "./recordForm";
import { CreateOnly, parseRecordId, RecordLoader, RecordScreen, useSaved } from "./RecordScreen";
import { SupplierItems } from "./SupplierItems";
import { useLoad } from "./useLoad";

const PATH = "/suppliers";

interface SupplierValues {
  name: string;
  is_active: boolean;
}

function validate(values: SupplierValues): FieldErrors<keyof SupplierValues> {
  const name = checkText(values.name, 200);
  return name === undefined ? {} : { name };
}

/** Only what the user changed, so a colleague's change to the other field survives. */
function patchBody(values: SupplierValues, initial: SupplierValues): SupplierPatch {
  const body: SupplierPatch = {};
  if (values.name !== initial.name) body.name = values.name;
  if (values.is_active !== initial.is_active) body.is_active = values.is_active;
  return body;
}

function SupplierForm({ supplier }: { supplier: Supplier | null }): React.JSX.Element {
  const { t } = useTranslation();
  const { onSaved, onLeave } = useSaved(PATH);
  const form = useRecordForm<SupplierValues>({
    initial: supplier === null ? { name: "", is_active: true } : { name: supplier.name, is_active: supplier.is_active },
    labels: { name: "field.name", is_active: "field.is_active" },
    validate,
    save: (values, initial) => (supplier === null ? createSupplier(values) : updateSupplier(supplier.id, patchBody(values, initial))),
    onSaved,
  });
  const { values, set, errorsOf, fieldId } = form;
  return (
    <RecordScreen titleKey={supplier === null ? "suppliers.new" : "suppliers.edit_title"} form={form} onLeave={onLeave} section={supplier === null ? null : <SupplierItems supplier={supplier.id} />}>
      {(disabled) => (
        <>
          <TextField id={fieldId("name")} label={t("field.name")} value={values.name} onChange={(v) => { set("name", v); }} error={errorsOf("name")} required autoComplete="off" disabled={disabled} />
          <CheckboxField id={fieldId("is_active")} label={t("field.is_active")} checked={values.is_active} onChange={(v) => { set("is_active", v); }} error={errorsOf("is_active")} disabled={disabled} />
        </>
      )}
    </RecordScreen>
  );
}

export function NewSupplierPage(): React.JSX.Element {
  return (
    <CreateOnly>
      <SupplierForm supplier={null} />
    </CreateOnly>
  );
}

function ExistingSupplier({ id }: { id: number }): React.JSX.Element {
  const loaded = useLoad(useCallback((signal: AbortSignal) => getSupplier(id, signal), [id]));
  return (
    <RecordLoader loaded={loaded} titleKey="suppliers.edit_title">
      {(supplier) => <SupplierForm supplier={supplier} />}
    </RecordLoader>
  );
}

export function SupplierPage(): React.JSX.Element {
  const id = parseRecordId(useParams()["id"]);
  return id === null ? <NotFoundState /> : <ExistingSupplier key={id} id={id} />;
}
