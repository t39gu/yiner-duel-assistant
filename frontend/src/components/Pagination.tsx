import React from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";

interface Props {
  total: number;
  page: number;
  pageSize: number;
  pageSizeOptions?: number[];
  onPageChange: (nextPage: number) => void;
  onPageSizeChange: (nextSize: number) => void;
}

function buildPageList(page: number, totalPages: number): Array<number | "ellipsis"> {
  if (totalPages <= 7) {
    return Array.from({ length: totalPages }, (_, i) => i + 1);
  }
  const pages: Array<number | "ellipsis"> = [1];
  const left = Math.max(2, page - 1);
  const right = Math.min(totalPages - 1, page + 1);

  if (left > 2) pages.push("ellipsis");
  for (let p = left; p <= right; p += 1) pages.push(p);
  if (right < totalPages - 1) pages.push("ellipsis");
  pages.push(totalPages);
  return pages;
}

export const Pagination: React.FC<Props> = ({
  total,
  page,
  pageSize,
  pageSizeOptions = [20, 50, 100],
  onPageChange,
  onPageSizeChange,
}) => {
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  if (total === 0) return null;

  const pageList = buildPageList(page, totalPages);

  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        justifyContent: "space-between",
        flexWrap: "wrap",
        gap: 10,
        marginTop: 14,
        paddingTop: 12,
        borderTop: "1px solid var(--border)",
        fontSize: 12.5,
      }}
    >
      <span style={{ color: "var(--text-muted)" }}>
        共 <strong style={{ color: "var(--text-primary)" }}>{total}</strong> 条 · 第{" "}
        <strong style={{ color: "var(--text-primary)" }}>{page}</strong> / {totalPages} 页
      </span>

      <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: 6 }}>
        <button
          className="btn btn-sm"
          disabled={page <= 1}
          onClick={() => onPageChange(page - 1)}
          style={{ display: "inline-flex", alignItems: "center", gap: 2 }}
        >
          <ChevronLeft size={14} /> 上一页
        </button>

        {pageList.map((item, idx) =>
          item === "ellipsis" ? (
            <span key={`el-${idx}`} style={{ padding: "0 4px", color: "var(--text-muted)" }}>
              …
            </span>
          ) : (
            <button
              key={item}
              className={`btn btn-sm ${item === page ? "btn-primary" : ""}`}
              style={{ minWidth: 32, justifyContent: "center" }}
              onClick={() => onPageChange(item)}
            >
              {item}
            </button>
          )
        )}

        <button
          className="btn btn-sm"
          disabled={page >= totalPages}
          onClick={() => onPageChange(page + 1)}
          style={{ display: "inline-flex", alignItems: "center", gap: 2 }}
        >
          下一页 <ChevronRight size={14} />
        </button>

        <select
          value={pageSize}
          onChange={(e) => onPageSizeChange(Number(e.target.value))}
          style={{ marginLeft: 4, fontSize: 12.5, padding: "4px 8px" }}
          aria-label="每页条数"
        >
          {pageSizeOptions.map((sz) => (
            <option key={sz} value={sz}>
              {sz} 条/页
            </option>
          ))}
        </select>
      </div>
    </div>
  );
};
