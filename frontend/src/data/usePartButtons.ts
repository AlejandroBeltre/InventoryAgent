import { supplierParts } from "../api/catalog";
import type { SupplierPart } from "../api/types";
import { partName } from "./partColumns";
import { useActivation, type Activation } from "./useActivation";

const setActive = (id: number, active: boolean): Promise<SupplierPart> => supplierParts.update(id, { is_active: active });

export function usePartButtons(reload: () => void): Activation<SupplierPart> {
  return useActivation<SupplierPart>({ rowName: partName, titleKey: "parts.deactivate_title", bodyKey: "parts.deactivate_body", setActive, onChanged: reload });
}
