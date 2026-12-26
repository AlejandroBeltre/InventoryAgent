import type React from "react";
import { useTranslation } from "react-i18next";

import { Icon } from "./Icon";

export const PAGE_SIZES: readonly number[] = [5, 10, 25];

interface PagerProps {
  page: number;
  pages: number;
  pageSize: number;
  onPage: (page: number) => void;
  onPageSize: (size: number) => void;
}

/** Previous, "Page X of Y", Next and rows per page. The ends are aria-disabled so focus is not lost. */
export function Pager({ page, pages, pageSize, onPage, onPageSize }: PagerProps): React.JSX.Element {
  const { t } = useTranslation();
  const go = (next: number): void => {
    if (next >= 1 && next <= pages) {
      onPage(next);
    }
  };
  return (
    <div className="pager">
      <label>
        {t("common.rows_per_page")}{" "}
        <select
          className="input autow"
          value={pageSize}
          onChange={(event) => {
            onPageSize(Number(event.target.value));
          }}
        >
          {PAGE_SIZES.map((size) => (
            <option key={size} value={size}>
              {size}
            </option>
          ))}
        </select>
      </label>
      <span>{t("common.page_of", { page, pages })}</span>
      <span className="rowactions">
        <button type="button" className="btn" aria-disabled={page <= 1 ? true : undefined} onClick={() => { go(page - 1); }}>
          <Icon name="chevron_left" />
          {t("common.previous")}
        </button>
        <button type="button" className="btn" aria-disabled={page >= pages ? true : undefined} onClick={() => { go(page + 1); }}>
          {t("common.next")}
          <Icon name="chevron_right" />
        </button>
      </span>
    </div>
  );
}
