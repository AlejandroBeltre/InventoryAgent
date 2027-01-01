import type { TFunction } from "i18next";
import type React from "react";
import { useTranslation } from "react-i18next";

import { useOnline } from "../api/connectivity";
import type { CurrencyCode, ProposalLine } from "../api/types";
import { Banner } from "../components/Banner";
import { FormSummary } from "../components/Field";
import { Icon } from "../components/Icon";
import { NOTHING } from "../data/cells";
import { QuantityField } from "../data/QuantityField";
import { messageText } from "../data/recordForm";
import { multiply, packText, quantityText } from "../i18n/decimals";
import type { Language } from "../i18n/language";
import { useLanguage } from "../i18n/useLanguage";
import { isQuantity, minimumOf, type QuantityProblem } from "./editRules";
import { Total, UnitCost } from "./parts";
import { EDIT_PROBLEMS, quantityId, type Edit, type EditDraft } from "./useEdit";

interface EditOrderProps {
  edit: Edit;
  draft: EditDraft;
  onDiscard: () => void;
}

/** The order as a form, in place of its risk checks and reasoning: those describe what is saved. */
export function EditOrder({ edit, draft, onDiscard }: EditOrderProps): React.JSX.Element {
  const { t } = useTranslation();
  const { contents: { proposal, lines }, refusal } = draft;
  return (
    <form
      className="review"
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        edit.save();
      }}
    >
      <div>
        {refusal === null ? <QuantityProblems draft={draft} /> : <Banner kind="danger" id={EDIT_PROBLEMS} title={t(`proposal.edit_${refusal}`)} />}
        <section className="card" aria-labelledby="edit-title">
          <h2 id="edit-title">{t("proposal.edit")}</h2>
          <p>{t("proposal.edit_intro")}</p>
          <ul className="lines">
            {lines.map((line) => (
              <EditLine key={line.id} line={line} currency={proposal.currency_code} edit={edit} draft={draft} />
            ))}
          </ul>
        </section>
      </div>
      <Changes edit={edit} draft={draft} onDiscard={onDiscard} />
    </form>
  );
}

function problemText(t: TFunction, language: Language, line: ProposalLine, problem: QuantityProblem): string {
  const inUnits = (quantity: string): string => quantityText(t, language, quantity, line.stock_unit);
  switch (problem.kind) {
    case "typed":
      return problem.messages.map((message) => messageText(t, language, message)).join(" ");
    case "minimum":
      return t("val.minimum_order", { moq: inUnits(minimumOf(line) ?? problem.least), quantity: inUnits(problem.least) });
    case "packs":
      return t("val.whole_packs", { lower: inUnits(problem.lower), upper: inUnits(problem.upper) });
    case "server":
      return problem.text;
  }
}

function QuantityProblems({ draft: { contents, problems } }: { draft: EditDraft }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const items = contents.lines.flatMap((line) => {
    const problem = problems[line.id];
    return problem === undefined ? [] : [{ fieldId: quantityId(line.id), label: line.item_name, message: problemText(t, language, line, problem) }];
  });
  return <FormSummary id={EDIT_PROBLEMS} items={items} />;
}

interface EditLineProps {
  line: ProposalLine;
  currency: CurrencyCode | null;
  edit: Edit;
  draft: EditDraft;
}

function EditLine({ line, currency, edit, draft }: EditLineProps): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const nameId = `edit-line-${String(line.id)}`;
  const text = draft.quantities[line.id] ?? "";
  const removed = draft.removed.has(line.id);
  const problem = draft.problems[line.id];
  const inUnits = (quantity: string): string => quantityText(t, language, quantity, line.stock_unit);
  const minimum = minimumOf(line);
  const proposed = line.plan.numbers?.quantity;
  return (
    <li className={removed ? "line line-off" : "line"}>
      <div className="linehead">
        <div className="linename">
          <h3 id={nameId}>{line.item_name}</h3>
          <p>
            <span className="mono">{line.item_sku}</span>
          </p>
        </div>
        <dl className="linenums">
          <div>
            <dt>{t("proposal.unit_cost")}</dt>
            <dd>
              <UnitCost value={line.unit_cost} currency={currency} />
            </dd>
          </div>
          <div>
            <dt>{t("proposal.amount")}</dt>
            <dd>{removed || !isQuantity(text) ? NOTHING : <Total value={multiply(text, line.unit_cost)} currency={currency} />}</dd>
          </div>
        </dl>
      </div>
      <div className="editrow" role="group" aria-labelledby={nameId}>
        {removed ? (
          <p>
            <b>{t("proposal.edit_removed")}</b>
          </p>
        ) : (
          <>
            <QuantityField
              id={quantityId(line.id)}
              label={t("proposal.quantity")}
              value={text}
              onChange={(next) => {
                edit.type(line.id, next);
              }}
              rule="positive"
              unit={line.stock_unit}
              error={problem === undefined ? null : problemText(t, language, line, problem)}
            />
            <div className="editfacts">
              {minimum === null ? null : (
                <p className="hint">{t("proposal.edit_rule", { pack: packText(t, language, line.pack_size, line.stock_unit, line.pack_unit), moq: inUnits(minimum) })}</p>
              )}
              {proposed === undefined ? null : <p className="hint">{t("proposal.edit_proposed", { quantity: inUnits(proposed) })}</p>}
              {problem === undefined || problem.nearest.length === 0 ? null : (
                <div className="actions">
                  {problem.nearest.map((quantity) => (
                    <button
                      key={quantity}
                      type="button"
                      className="btn"
                      onClick={() => {
                        edit.use(line.id, quantity);
                      }}
                    >
                      {t("proposal.edit_use", { quantity: inUnits(quantity) })}
                    </button>
                  ))}
                </div>
              )}
            </div>
          </>
        )}
        <button
          key="toggle"
          type="button"
          className="btn btn-quiet"
          onClick={() => {
            edit.toggle(line.id);
          }}
        >
          <Icon name={removed ? "undo" : "close"} />
          {t(removed ? "proposal.edit_undo" : "proposal.edit_remove")}
          <span className="sr-only">: {line.item_name}</span>
        </button>
      </div>
    </li>
  );
}

const EFFECTS = ["proposal.edit_effect_checks", "proposal.edit_effect_editor", "proposal.edit_effect_removed", "proposal.edit_effect_expiry"] as const;

/** In place of the decision card: what changes, what saving means, and Save. */
function Changes({ edit: { summary, busy, failure }, draft, onDiscard }: EditOrderProps): React.JSX.Element {
  const { t } = useTranslation();
  const online = useOnline();
  const { proposal } = draft.contents;
  const { changed, removed, total } = summary;
  return (
    <section className="card decision" aria-labelledby="changes-title">
      <h2 id="changes-title">{t("proposal.edit_changes")}</h2>
      <div aria-live="polite">
        <dl className="facts">
          <dt>{t("proposal.edit_total_now")}</dt>
          <dd>
            <Total value={proposal.total} currency={proposal.currency_code} />
          </dd>
          <dt>{t("proposal.edit_total_new")}</dt>
          <dd>
            <b className="big">{total === null ? NOTHING : <Total value={total} currency={proposal.currency_code} />}</b>
          </dd>
        </dl>
        {changed + removed > 0 ? (
          <ul className="effects">
            {changed > 0 ? <li>{t("proposal.edit_count_changed", { count: changed })}</li> : null}
            {removed > 0 ? <li>{t("proposal.edit_count_removed", { count: removed })}</li> : null}
          </ul>
        ) : total === null ? null : (
          <p className="hint">{t("proposal.edit_none")}</p>
        )}
      </div>
      <div className="banner banner-info">
        <ul className="effects">
          {EFFECTS.map((key) => (
            <li key={key}>{t(key)}</li>
          ))}
        </ul>
      </div>
      <div className="actions stacked">
        {/* Offline it looks unavailable but still answers with the network error (flows.md "Offline"). */}
        <button type="submit" className="btn btn-primary" aria-disabled={busy || failure.blocked || !online ? true : undefined}>
          {busy ? t("common.saving") : t("proposal.edit_save")}
        </button>
        <button type="button" className="btn" aria-disabled={busy ? true : undefined} onClick={busy ? undefined : onDiscard}>
          {t("dialog.discard")}
        </button>
      </div>
    </section>
  );
}
