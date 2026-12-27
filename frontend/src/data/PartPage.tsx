import type React from "react";

import { allItems, allSuppliers, listUnits, supplierParts } from "../api/catalog";
import type { Item, Supplier, SupplierPart, Unit } from "../api/types";
import { itemOf, type ItemChoice, type NamedChoice } from "./choices";
import { PartFields, usePartForm } from "./PartForm";
import { ExistingRecord, NewRecord, RecordScreen, useSaved } from "./RecordScreen";

const PATH = "/supplier-parts";

interface PartFormProps {
  part: SupplierPart | null;
  items: ItemChoice[];
  suppliers: NamedChoice[];
  units: Unit[];
}

function PartForm({ part, items, suppliers, units }: PartFormProps): React.JSX.Element {
  const { onSaved, onLeave } = useSaved(PATH);
  const form = usePartForm({ part, onSaved });
  return (
    <RecordScreen titleKey={part === null ? "parts.new_title" : "parts.edit_title"} form={form} onLeave={onLeave}>
      {(disabled) => <PartFields form={form} items={items} suppliers={suppliers} units={units} disabled={disabled} supplierFixed={part !== null} itemFixed={part !== null} />}
    </RecordScreen>
  );
}

// New parts are refused on an inactive item or supplier, so those are not offered.
const loadChoices = (signal: AbortSignal): Promise<[Item[], Supplier[], Unit[]]> =>
  Promise.all([allItems({ is_active: true }, signal), allSuppliers({ is_active: true }, signal), listUnits(signal)]);

export function NewPartPage(): React.JSX.Element {
  return (
    <NewRecord titleKey="parts.new_title" loadChoices={loadChoices}>
      {([items, suppliers, units]) => <PartForm part={null} items={items} suppliers={suppliers} units={units} />}
    </NewRecord>
  );
}

const getPart = (id: number, signal?: AbortSignal): Promise<[SupplierPart, Unit[]]> => Promise.all([supplierParts.get(id, signal), listUnits(signal)]);

export function PartPage(): React.JSX.Element {
  return (
    <ExistingRecord titleKey="parts.edit_title" get={getPart}>
      {([part, units]) => <PartForm part={part} items={[itemOf(part)]} suppliers={[{ id: part.supplier, name: part.supplier_name }]} units={units} />}
    </ExistingRecord>
  );
}
