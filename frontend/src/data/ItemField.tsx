import type React from "react";
import { useTranslation } from "react-i18next";

import { SelectField } from "../components/Field";
import { itemOptions, type ItemChoice } from "./choices";

interface ItemFieldProps {
  id: string;
  items: readonly ItemChoice[];
  value: string;
  onChange: (value: string) => void;
  error: string[];
  disabled: boolean;
}

export function ItemField({ items, ...field }: ItemFieldProps): React.JSX.Element {
  const { t } = useTranslation();
  return <SelectField {...field} label={t("field.item")} options={itemOptions(t, items)} required />;
}
