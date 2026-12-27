import type React from "react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { downloadTemplate } from "../api/imports";
import type { ImportEntity } from "../api/types";
import { ErrorBanner } from "../components/Banner";
import { QUANTITY_DECIMALS } from "../data/checks";
import type { Language } from "../i18n/language";
import { useLanguage } from "../i18n/useLanguage";
import { DownloadButton } from "./DownloadButton";
import { ENTITIES } from "./importText";
import { StepHeading } from "./parts";
import { useDownload } from "./useDownload";

interface ChooseStepProps {
  entity: ImportEntity;
  onEntity: (entity: ImportEntity) => void;
  onNext: () => void;
}

/** Step 1: what to import, and its template. */
export function ChooseStep({ entity, onEntity, onNext }: ChooseStepProps): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const [chosen, setChosen] = useState<Language | null>(null);
  const download = useDownload();
  const templateLanguage = chosen ?? language;

  const template = (type: "csv" | "xlsx", label: string): React.JSX.Element => (
    <DownloadButton
      download={download}
      label={label}
      get={() => downloadTemplate(entity, { type, language: templateLanguage })}
      fileName={`${entity}-${templateLanguage}.${type}`}
    />
  );

  return (
    <>
      <StepHeading>{t("import.entity_label")}</StepHeading>
      <fieldset className="choices">
        <legend className="sr-only">{t("import.entity_label")}</legend>
        {ENTITIES.map((option) => (
          <div className="check" key={option}>
            <input
              type="radio"
              name="entity"
              id={`entity-${option}`}
              value={option}
              checked={option === entity}
              onChange={() => {
                onEntity(option);
              }}
            />
            <label htmlFor={`entity-${option}`}>{t(`import.entity.${option}`)}</label>
          </div>
        ))}
      </fieldset>
      <h2>{t("import.template_title")}</h2>
      <p>{t("import.template_body")}</p>
      <p>{t("import.decimal_note", { decimals: QUANTITY_DECIMALS })}</p>
      <div className="field">
        <label htmlFor="template-language">{t("import.template_language")}</label>
        <select
          id="template-language"
          className="input"
          value={templateLanguage}
          onChange={(event) => {
            setChosen(event.target.value as Language);
          }}
        >
          <option value="en" lang="en">
            {t("lang.en")}
          </option>
          <option value="es" lang="es">
            {t("lang.es")}
          </option>
        </select>
      </div>
      <div className="actions">
        {template("csv", t("import.template_csv"))}
        {template("xlsx", t("import.template_xlsx"))}
      </div>
      {download.failure.error === null ? null : <ErrorBanner error={download.failure.error} />}
      <div className="actions">
        <button type="button" className="btn btn-primary" onClick={onNext}>
          {t("common.next")}
        </button>
        <Link className="btn" to="/items">
          {t("common.cancel")}
        </Link>
      </div>
    </>
  );
}
