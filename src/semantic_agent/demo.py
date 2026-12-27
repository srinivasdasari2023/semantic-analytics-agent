"""An invented company with realistic, untidy files.

Northlight Cooling sells cooling equipment to hospitals, laboratories and offices. The company,
its customers and its figures do not exist. The files contain the problems that real exports have:
titles above tables, total rows, several date formats, amounts with symbols, months as columns,
an order's freight that must not be summed per line, and stock levels at month ends.
"""

from __future__ import annotations

import csv
import json
import random
from datetime import date, timedelta
from pathlib import Path

import openpyxl

SEED = 7
REGIONS = {"North": "Delhi", "South": "Chennai", "West": "Mumbai", "East": "Kolkata"}
SEGMENTS = ["Hospital", "Laboratory", "Office", "Data centre"]
CATEGORIES = {
    "Chillers": (["Glacier 40", "Glacier 80", "Polar Mini"], 52_000, 0.70),
    "Air handling": (["AeroUnit S", "AeroUnit L", "CleanAir 5"], 18_000, 0.64),
    "Controls": (["ThermoLogic", "SmartValve", "RoomSense", "GateWay One"], 2_400, 0.45),
    "Spare parts": (["Filter set", "Belt kit", "Compressor oil", "Fan motor"], 320, 0.52),
}
REPS = [
    ("R01", "Asha Menon", "South"), ("R02", "Vikram Shah", "West"), ("R03", "Neha Gupta", "North"),
    ("R04", "Arjun Bose", "East"), ("R05", "Leela Nair", "South"), ("R06", "Kabir Mehta", "West"),
]  # fmt: skip
FIRST = ["Lotus", "Sunrise", "Apex", "Banyan", "Coral", "Crescent", "Everest", "Ganga", "Harbour"]
FIRST += ["Indigo", "Jasmine", "Kaveri", "Meridian", "Nova", "Orchid", "Pioneer", "Sapphire"]
KIND = {"Hospital": "Hospital", "Laboratory": "Labs", "Office": "Towers", "Data centre": "Data"}
START, END = date(2024, 1, 1), date(2025, 12, 31)


def write_demo(folder: Path) -> list[Path]:
    rng = random.Random(SEED)
    folder.mkdir(parents=True, exist_ok=True)
    products = _products(rng)
    customers = _customers(rng)
    orders, lines = _orders(rng, customers, products)
    return [
        _company_book(folder / "company.xlsx", customers),
        _csv(
            folder / "products.csv",
            ["SKU", "Product Name", "Category", "List Price", "Unit Cost"],
            [
                [str(p[k]) for k in ("sku", "name", "category")]
                + [f"{p[k]:.2f}" for k in ("price", "cost")]
                for p in products
            ],
        ),
        _csv(
            folder / "orders.csv",
            ["Order No", "Customer ID", "Sales Rep Code", "Order Date", "Delivery Date", "Status",
             "Freight"],
            orders,
        ),
        _csv(
            folder / "order_lines.csv",
            ["Order No", "SKU", "Qty", "Unit Price", "Discount %"],
            lines,
        ),
        _targets(folder / "sales_targets.csv", rng),
        _stock(folder / "stock_snapshots.csv", rng, products),
        _returns(folder / "returns.json", rng, orders, lines),
    ]  # fmt: skip


def _csv(path: Path, header: list[str], rows: list[list[str]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def _products(rng: random.Random) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for category, (names, base, cost) in CATEGORIES.items():
        for name in names:
            price = round(base * rng.uniform(0.6, 1.6), -1)
            result.append(
                {
                    "sku": f"{category[:2].upper()}-{len(result) + 101}",
                    "name": name,
                    "category": category,
                    "price": price,
                    "cost": round(price * cost * rng.uniform(0.9, 1.1), 2),
                }
            )
    return result


def _customers(rng: random.Random) -> list[list[str]]:
    rows = []
    names = [f"{first} {KIND[segment]}" for first in FIRST for segment in SEGMENTS]
    rng.shuffle(names)
    segment_of = {word: segment for segment, word in KIND.items()}
    for number, name in enumerate(names[:60], 1):
        region = rng.choices(list(REGIONS), [3, 3, 4, 2])[0]
        segment = segment_of[name.split()[-1]]
        since = date(2018, 1, 1) + timedelta(days=rng.randrange(2100))
        rows.append([f"C{number:04d}", name, segment, region, since.isoformat()])
    return rows


def _company_book(path: Path, customers: list[list[str]]) -> Path:
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "Customers"
    sheet.append(["Northlight Cooling: customer list (invented data)"])
    sheet.append([])
    sheet.append(["Customer ID", "Customer Name", "Segment", "Region", "Customer Since"])
    for row in customers:
        sheet.append([*row[:4], date.fromisoformat(row[4])])
    sheet = book.create_sheet("Regions")
    sheet.append(["Region", "Head Office"])
    for region, city in REGIONS.items():
        sheet.append([region, city])
    sheet = book.create_sheet("Sales Reps")
    sheet.append(["Rep Code", "Rep Name", "Home Region"])
    for rep in REPS:
        sheet.append(list(rep))
    book.save(path)
    return path


def _orders(
    rng: random.Random, customers: list[list[str]], products: list[dict[str, object]]
) -> tuple[list[list[str]], list[list[str]]]:
    orders, lines = [], []
    weights = [rng.paretovariate(1.4) for _ in customers]
    weights[-2:] = [0, 0]  # two customers who never ordered
    number = 24_000
    day = START
    while day <= END:
        months = (day.year - START.year) * 12 + day.month
        summer = 1.5 if day.month in {4, 5, 6} else 1.0
        expected = (3.2 + 0.07 * months) * summer * (0.25 if day.weekday() >= 5 else 1)
        for _ in range(int(expected) + (rng.random() < expected % 1)):
            customer = rng.choices(customers, weights)[0]
            region = customer[3]
            weak = (day.year, day.month) == (2025, 9) and region == "West"
            if weak and rng.random() < 0.6:
                continue  # the event that "why did revenue fall in September" should find
            number += 1
            reps = [r[0] for r in REPS if r[2] == region]
            status = "Cancelled" if rng.random() < 0.03 else "Delivered"
            delivered = day + timedelta(days=rng.randrange(3, 30))
            written = day.strftime("%d/%m/%Y")
            freight = f"₹{rng.uniform(400, 9000):,.2f}"
            orders.append(
                [str(number), customer[0], rng.choice(reps), written,
                 delivered.strftime("%d-%b-%Y") if status == "Delivered" else "", status, freight]
            )  # fmt: skip
            chosen = rng.sample(products, rng.choices([1, 2, 3, 4], [4, 3, 2, 1])[0])
            for product in chosen:
                price = float(str(product["price"]))
                quantity = 1 if price > 10_000 else rng.randrange(1, 12 if price > 1000 else 60)
                discount = rng.choice(["0%", "0%", "0%", "5%", "10%", "15%"])
                sold = price * (1.04 if day.year == 2025 else 1)
                lines.append(
                    [str(number), str(product["sku"]), str(quantity), f"₹{sold:,.2f}", discount]
                )
        day += timedelta(days=1)
    return orders, lines


def _targets(path: Path, rng: random.Random) -> Path:
    """Months as columns, with a total row at the bottom, as planners like to send it."""
    months = [date(2025, m, 1) for m in range(1, 13)]
    rows = []
    for share in (0.24, 0.27, 0.32, 0.17):  # North, South, West, East
        base = 6_300_000 * share
        rows.append([base * (1.45 if m.month in {4, 5, 6} else 1) * rng.uniform(0.95, 1.05)
                     for m in months])  # fmt: skip
    totals = [sum(column) for column in zip(*rows, strict=True)]
    text = [[r, *(f"{v:,.0f}" for v in values)] for r, values in zip(REGIONS, rows, strict=True)]
    text.append(["Total", *(f"{v:,.0f}" for v in totals)])
    return _csv(path, ["Region", *(m.strftime("%b %Y") for m in months)], text)


def _stock(path: Path, rng: random.Random, products: list[dict[str, object]]) -> Path:
    rows = []
    level = {
        (str(p["sku"]), w): rng.randrange(20, 200) for p in products for w in ("Pune", "Hosur")
    }
    month = START
    while month <= END:
        following = date(month.year + month.month // 12, month.month % 12 + 1, 1)
        for (sku, warehouse), units in level.items():
            level[sku, warehouse] = max(0, units + rng.randrange(-30, 31))
            day = (following - timedelta(days=1)).isoformat()
            rows.append([day, warehouse, sku, str(level[sku, warehouse])])
        month = following
    return _csv(path, ["Snapshot Date", "Warehouse", "SKU", "Units On Hand"], rows)


def _returns(
    path: Path, rng: random.Random, orders: list[list[str]], lines: list[list[str]]
) -> Path:
    placed = {o[0]: date(int(o[3][6:]), int(o[3][3:5]), int(o[3][:2])) for o in orders}
    reasons = ["Damaged in transit", "Wrong item", "Faulty", "No longer needed"]
    records: list[dict[str, object]] = []
    for line in rng.sample(lines, len(lines) // 25):
        when = placed[line[0]] + timedelta(days=rng.randrange(10, 45))
        if when > END:
            continue
        records.append(
            {
                "return_id": f"RT{len(records) + 1:04d}",
                "order_no": int(line[0]),
                "sku": line[1],
                "return_date": when.isoformat(),
                "returned_qty": rng.randint(1, int(line[2])),
                "details": {"reason": rng.choice(reasons), "inspected": rng.random() < 0.8},
            }
        )
    path.write_text(json.dumps(records, indent=1), encoding="utf-8")
    return path
