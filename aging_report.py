#!/usr/bin/env python3
"""账龄分析命令行工具

读取多个月度应收账款明细 CSV 文件，自动进行账龄分类、汇总，并生成
Markdown 和 CSV 格式的分析报告。

用法:
    python aging_report.py <csv_file1> [csv_file2 ...] [options]
"""

import csv
import sys
import os
import argparse
from datetime import datetime, date
from collections import defaultdict
from dataclasses import dataclass, field
from typing import List, Dict, Optional, Tuple

AGING_BUCKETS = [
    ("0-30天", 0, 30),
    ("31-60天", 31, 60),
    ("61-90天", 61, 90),
    ("90+天", 91, float("inf")),
]

DEFAULT_LARGE_THRESHOLD = 50000.0


@dataclass
class Invoice:
    invoice_no: str
    customer: str
    salesperson: str
    invoice_date: date
    due_date: date
    total_amount: float
    paid_amount: float
    outstanding: float = 0.0
    aging_days: int = 0

    def __post_init__(self):
        self.outstanding = round(self.total_amount - self.paid_amount, 2)


@dataclass
class AgingSummary:
    customer: str
    salesperson: str
    bucket_amounts: Dict[str, float] = field(default_factory=lambda: defaultdict(float))
    total_outstanding: float = 0.0

    def add_invoice(self, invoice: Invoice, bucket_name: str):
        self.bucket_amounts[bucket_name] += invoice.outstanding
        self.total_outstanding += invoice.outstanding


def parse_date(value: str) -> Optional[date]:
    value = value.strip()
    if not value:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%m/%d/%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"无法解析日期: {value}")


def parse_float(value: str) -> float:
    if value is None or str(value).strip() == "":
        return 0.0
    cleaned = str(value).replace(",", "").replace("￥", "").replace("¥", "").strip()
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def read_csv_files(file_paths: List[str]) -> List[Invoice]:
    invoices: List[Invoice] = []
    seen = set()

    required_columns = {
        "invoice_no": ["发票号", "单据号", "单据编号", "invoice_no", "invoice number"],
        "customer": ["客户", "客户名称", "customer", "customer name"],
        "salesperson": ["销售员", "业务员", "salesperson", "sales", "salesman"],
        "invoice_date": ["开票日期", "单据日期", "invoice_date", "invoice date"],
        "due_date": ["到期日期", "收款日期", "due_date", "due date"],
        "total_amount": ["金额", "应收金额", "单据金额", "total_amount", "amount"],
        "paid_amount": ["已收金额", "收款金额", "paid_amount", "paid"],
    }

    for file_path in file_paths:
        if not os.path.exists(file_path):
            print(f"警告: 文件不存在: {file_path}", file=sys.stderr)
            continue

        with open(file_path, mode="r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            headers = reader.fieldnames or []

            col_map = {}
            for key, aliases in required_columns.items():
                for alias in aliases:
                    for h in headers:
                        if h.strip().lower() == alias.lower():
                            col_map[key] = h
                            break
                    if key in col_map:
                        break

            missing = [k for k in required_columns if k not in col_map]
            if missing:
                print(f"警告: 文件 {file_path} 缺少列: {missing}, 跳过", file=sys.stderr)
                continue

            for row_num, row in enumerate(reader, start=2):
                try:
                    inv_no = (row.get(col_map["invoice_no"]) or "").strip()
                    if not inv_no:
                        continue
                    if inv_no in seen:
                        continue
                    seen.add(inv_no)

                    inv = Invoice(
                        invoice_no=inv_no,
                        customer=(row.get(col_map["customer"]) or "").strip(),
                        salesperson=(row.get(col_map["salesperson"]) or "").strip(),
                        invoice_date=parse_date(row.get(col_map["invoice_date"], "")),
                        due_date=parse_date(row.get(col_map["due_date"], "")),
                        total_amount=parse_float(row.get(col_map["total_amount"], "")),
                        paid_amount=parse_float(row.get(col_map["paid_amount"], "")),
                    )
                    if inv.outstanding > 0:
                        invoices.append(inv)
                except Exception as e:
                    print(f"警告: 文件 {file_path} 第 {row_num} 行解析失败: {e}", file=sys.stderr)
                    continue

    return invoices


def calculate_aging(invoices: List[Invoice], report_date: Optional[date] = None) -> None:
    if report_date is None:
        report_date = date.today()
    for inv in invoices:
        delta = report_date - inv.due_date
        inv.aging_days = max(0, delta.days)


def get_bucket_name(aging_days: int) -> str:
    for name, min_days, max_days in AGING_BUCKETS:
        if min_days <= aging_days <= max_days:
            return name
    return "90+天"


def summarize_by_customer(invoices: List[Invoice]) -> Dict[str, AgingSummary]:
    summary: Dict[str, AgingSummary] = {}
    for inv in invoices:
        key = inv.customer
        if key not in summary:
            summary[key] = AgingSummary(customer=inv.customer, salesperson=inv.salesperson)
        bucket = get_bucket_name(inv.aging_days)
        summary[key].add_invoice(inv, bucket)
    return summary


def summarize_by_salesperson(invoices: List[Invoice]) -> Dict[str, AgingSummary]:
    summary: Dict[str, AgingSummary] = {}
    for inv in invoices:
        key = inv.salesperson or "(未分配)"
        if key not in summary:
            summary[key] = AgingSummary(customer="", salesperson=key)
        bucket = get_bucket_name(inv.aging_days)
        summary[key].add_invoice(inv, bucket)
    return summary


def find_large_overdue(invoices: List[Invoice], threshold: float) -> List[Invoice]:
    result = [inv for inv in invoices if inv.aging_days > 30 and inv.outstanding >= threshold]
    result.sort(key=lambda x: (-x.outstanding, -x.aging_days))
    return result


def format_amount(value: float) -> str:
    return f"{value:,.2f}"


def generate_customer_markdown(customer_summary: Dict[str, AgingSummary], report_date: date) -> str:
    lines = []
    lines.append(f"## 账龄分析报告 - 按客户汇总（{report_date}）\n")

    sorted_customers = sorted(
        customer_summary.items(), key=lambda x: -x[1].total_outstanding
    )

    bucket_headers = [b[0] for b in AGING_BUCKETS]
    lines.append("| 客户 | 销售员 | " + " | ".join(bucket_headers) + " | 未收余额合计 |")
    lines.append("| --- | --- | " + " | ".join(["---:" for _ in bucket_headers]) + " | ---: |")

    total_by_bucket: Dict[str, float] = defaultdict(float)
    grand_total = 0.0

    for customer, s in sorted_customers:
        if s.total_outstanding <= 0:
            continue
        row_values = [format_amount(s.bucket_amounts.get(b[0], 0.0)) for b in AGING_BUCKETS]
        for b in AGING_BUCKETS:
            total_by_bucket[b[0]] += s.bucket_amounts.get(b[0], 0.0)
        grand_total += s.total_outstanding
        lines.append(
            f"| {customer} | {s.salesperson or '-'} | "
            + " | ".join(row_values)
            + f" | {format_amount(s.total_outstanding)} |"
        )

    total_row = [format_amount(total_by_bucket[b[0]]) for b in AGING_BUCKETS]
    lines.append(
        "| **合计** | - | " + " | ".join(f"**{v}**" for v in total_row) + f" | **{format_amount(grand_total)}** |"
    )
    lines.append("")
    return "\n".join(lines)


def generate_salesperson_markdown(sales_summary: Dict[str, AgingSummary], report_date: date) -> str:
    lines = []
    lines.append(f"## 账龄分析报告 - 按销售员汇总（{report_date}）\n")

    sorted_sales = sorted(
        sales_summary.items(), key=lambda x: -x[1].total_outstanding
    )

    bucket_headers = [b[0] for b in AGING_BUCKETS]
    lines.append("| 销售员 | " + " | ".join(bucket_headers) + " | 未收余额合计 |")
    lines.append("| --- | " + " | ".join(["---:" for _ in bucket_headers]) + " | ---: |")

    total_by_bucket: Dict[str, float] = defaultdict(float)
    grand_total = 0.0

    for sales, s in sorted_sales:
        if s.total_outstanding <= 0:
            continue
        row_values = [format_amount(s.bucket_amounts.get(b[0], 0.0)) for b in AGING_BUCKETS]
        for b in AGING_BUCKETS:
            total_by_bucket[b[0]] += s.bucket_amounts.get(b[0], 0.0)
        grand_total += s.total_outstanding
        lines.append(
            f"| {sales} | "
            + " | ".join(row_values)
            + f" | {format_amount(s.total_outstanding)} |"
        )

    total_row = [format_amount(total_by_bucket[b[0]]) for b in AGING_BUCKETS]
    lines.append(
        "| **合计** | " + " | ".join(f"**{v}**" for v in total_row) + f" | **{format_amount(grand_total)}** |"
    )
    lines.append("")
    return "\n".join(lines)


def generate_large_overdue_markdown(large_invoices: List[Invoice], threshold: float) -> str:
    lines = []
    lines.append(f"## 大额逾期单据（≥ ¥{format_amount(threshold)} 且逾期 > 30 天）\n")

    if not large_invoices:
        lines.append("> 暂未发现大额逾期单据。\n")
        return "\n".join(lines)

    lines.append("| 发票号 | 客户 | 销售员 | 开票日期 | 到期日期 | 账龄(天) | 未收金额 |")
    lines.append("| --- | --- | --- | --- | --- | ---: | ---: |")

    total = 0.0
    for inv in large_invoices:
        lines.append(
            f"| {inv.invoice_no} | {inv.customer} | {inv.salesperson or '-'} | "
            f"{inv.invoice_date} | {inv.due_date} | {inv.aging_days} | {format_amount(inv.outstanding)} |"
        )
        total += inv.outstanding

    lines.append(f"| **合计** | - | - | - | - | - | **{format_amount(total)}** |")
    lines.append("")
    return "\n".join(lines)


def generate_full_markdown(
    customer_summary: Dict[str, AgingSummary],
    sales_summary: Dict[str, AgingSummary],
    large_invoices: List[Invoice],
    report_date: date,
    threshold: float,
) -> str:
    parts = []
    parts.append(f"# 应收账款账龄分析报告\n")
    parts.append(f"> 报告日期: {report_date}\n")
    parts.append(generate_customer_markdown(customer_summary, report_date))
    parts.append(generate_salesperson_markdown(sales_summary, report_date))
    parts.append(generate_large_overdue_markdown(large_invoices, threshold))
    return "\n".join(parts)


def write_customer_csv(summary: Dict[str, AgingSummary], output_path: str) -> None:
    bucket_names = [b[0] for b in AGING_BUCKETS]
    with open(output_path, mode="w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["客户", "销售员"] + bucket_names + ["未收余额合计"])
        for customer, s in sorted(summary.items(), key=lambda x: -x[1].total_outstanding):
            if s.total_outstanding <= 0:
                continue
            row = [customer, s.salesperson or "-"]
            row += [round(s.bucket_amounts.get(b[0], 0.0), 2) for b in AGING_BUCKETS]
            row.append(round(s.total_outstanding, 2))
            writer.writerow(row)


def write_salesperson_csv(summary: Dict[str, AgingSummary], output_path: str) -> None:
    bucket_names = [b[0] for b in AGING_BUCKETS]
    with open(output_path, mode="w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["销售员"] + bucket_names + ["未收余额合计"])
        for sales, s in sorted(summary.items(), key=lambda x: -x[1].total_outstanding):
            if s.total_outstanding <= 0:
                continue
            row = [sales]
            row += [round(s.bucket_amounts.get(b[0], 0.0), 2) for b in AGING_BUCKETS]
            row.append(round(s.total_outstanding, 2))
            writer.writerow(row)


def write_large_overdue_csv(invoices: List[Invoice], output_path: str) -> None:
    with open(output_path, mode="w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["发票号", "客户", "销售员", "开票日期", "到期日期", "账龄(天)", "未收金额"])
        for inv in invoices:
            writer.writerow([
                inv.invoice_no, inv.customer, inv.salesperson or "-",
                inv.invoice_date, inv.due_date, inv.aging_days, round(inv.outstanding, 2)
            ])


def write_full_detail_csv(invoices: List[Invoice], output_path: str) -> None:
    with open(output_path, mode="w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["发票号", "客户", "销售员", "开票日期", "到期日期", "应收金额", "已收金额", "未收金额", "账龄(天)", "账龄区间"])
        for inv in invoices:
            writer.writerow([
                inv.invoice_no, inv.customer, inv.salesperson or "-",
                inv.invoice_date, inv.due_date,
                round(inv.total_amount, 2), round(inv.paid_amount, 2), round(inv.outstanding, 2),
                inv.aging_days, get_bucket_name(inv.aging_days)
            ])


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="应收账款账龄分析工具 - 读取月度明细 CSV，生成账龄分析报告",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python aging_report.py may_2024.csv june_2024.csv
  python aging_report.py data/*.csv -o report --threshold 100000
  python aging_report.csv data/*.csv -d 2024-06-30
        """,
    )
    parser.add_argument(
        "csv_files",
        nargs="+",
        help="一个或多个应收账款明细 CSV 文件路径",
    )
    parser.add_argument(
        "-o", "--output-prefix",
        default="aging_report",
        help="输出文件前缀 (默认: aging_report)",
    )
    parser.add_argument(
        "-d", "--report-date",
        default=None,
        help="报告日期 YYYY-MM-DD (默认: 今天)",
    )
    parser.add_argument(
        "-t", "--threshold",
        type=float,
        default=DEFAULT_LARGE_THRESHOLD,
        help=f"大额逾期阈值 (默认: {DEFAULT_LARGE_THRESHOLD})",
    )
    parser.add_argument(
        "--no-markdown",
        action="store_true",
        help="不生成 Markdown 报告",
    )
    parser.add_argument(
        "--no-csv",
        action="store_true",
        help="不生成 CSV 报告",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    report_date = date.today()
    if args.report_date:
        try:
            report_date = datetime.strptime(args.report_date, "%Y-%m-%d").date()
        except ValueError:
            print(f"错误: 报告日期格式错误: {args.report_date}, 请使用 YYYY-MM-DD", file=sys.stderr)
            return 1

    print(f"正在读取 CSV 文件...", file=sys.stderr)
    invoices = read_csv_files(args.csv_files)
    if not invoices:
        print("错误: 未读取到有效数据", file=sys.stderr)
        return 1

    print(f"共读取到 {len(invoices)} 条未收记录", file=sys.stderr)

    calculate_aging(invoices, report_date)

    customer_summary = summarize_by_customer(invoices)
    sales_summary = summarize_by_salesperson(invoices)
    large_invoices = find_large_overdue(invoices, args.threshold)

    output_prefix = args.output_prefix

    if not args.no_markdown:
        md_path = f"{output_prefix}.md"
        md_content = generate_full_markdown(
            customer_summary, sales_summary, large_invoices, report_date, args.threshold
        )
        with open(md_path, mode="w", encoding="utf-8") as f:
            f.write(md_content)
        print(f"已生成 Markdown 报告: {md_path}", file=sys.stderr)

    if not args.no_csv:
        write_customer_csv(customer_summary, f"{output_prefix}_by_customer.csv")
        write_salesperson_csv(sales_summary, f"{output_prefix}_by_salesperson.csv")
        write_large_overdue_csv(large_invoices, f"{output_prefix}_large_overdue.csv")
        write_full_detail_csv(invoices, f"{output_prefix}_detail.csv")
        print(f"已生成 CSV 报告 (按客户/销售员/大额逾期/明细)", file=sys.stderr)

    print("完成!", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
