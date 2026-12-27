"""The business vocabulary used to interpret column names."""

NOT_ADDITIVE = {
    "price", "rate", "percent", "percentage", "ratio", "temperature", "humidity", "pressure",
    "score", "rating", "age", "average", "speed", "latitude", "longitude", "index", "efficiency",
    "utilisation", "utilization", "yield", "probability", "oee", "voltage", "setpoint", "rpm",
    "reading", "measurement", "vibration", "median", "mean", "minimum", "maximum", "ph", "lat",
    "lng", "lon", "width", "height", "length",
}  # fmt: skip
SNAPSHOT = {
    "balance", "stock", "inventory", "hand", "headcount", "outstanding", "closing", "opening",
    "backlog", "wip", "mrr", "arr", "receivable", "payable", "occupancy",
}  # fmt: skip
SNAPSHOT_TABLE = {"snapshot", "stock", "inventory", "balance", "position", "holding"}
MOVEMENT_TABLE = {"transaction", "movement", "receipt", "issue", "transfer", "adjustment"}
MONEY = {
    "amount", "revenue", "sales", "cost", "price", "profit", "tax", "vat", "gst", "freight", "fee",
    "charge", "spend", "budget", "salary", "wage", "payment", "paid", "refund", "turnover",
    "income", "expense", "balance", "invoiced", "billed", "subtotal", "penalty", "commission",
    "value", "mrr", "arr", "cogs", "receivable", "payable", "due",
}  # fmt: skip
QUANTITY = {"quantity", "unit", "piece", "pcs", "volume"}
ADDITIVE = MONEY - {"price"} | QUANTITY | {
    "total", "hour", "minute", "second", "millisecond", "duration", "weight", "target", "actual",
    "forecast", "plan", "energy", "kwh", "consumption", "downtime", "output", "produced", "defect",
    "count", "click", "impression", "visit", "session", "byte", "scrap", "distance", "km", "kg",
    "tonne", "litre", "score", "goal", "attendance", "view", "download", "signup",
}  # fmt: skip
# Numbers that name a group instead of measuring something.
GROUPS = {
    "year", "month", "quarter", "week", "day", "priority", "grade", "class", "floor", "stage",
    "rank", "tier", "version", "period", "zone", "line", "batch", "lot", "shift", "extension",
    "level", "position", "step", "sequence",
}  # fmt: skip
DETAIL = {
    "description", "note", "comment", "address", "phone", "fax", "email", "url", "path", "photo",
    "password", "remark", "mobile", "homepage", "website", "username", "image", "ssn", "iban",
    "address2", "link", "page", "extension", "notes",
}  # fmt: skip
REVENUE = {"revenue", "sales", "turnover", "income"}
REVENUE_LIKE = REVENUE | {"amount", "total", "value", "invoiced", "billed", "subtotal"}
NOT_REVENUE = {
    "budget", "target", "forecast", "plan", "tax", "vat", "gst", "freight", "discount", "refund",
    "return", "returned", "cost", "salary", "wage", "fee", "expense", "purchase", "supplier",
    "penalty", "commission", "stock", "inventory", "balance", "payroll", "profit", "claim",
    "credit", "due", "shipping", "actual", "defect",
}  # fmt: skip
SPLIT_MONEY = {"currency"}
SPLIT_QUANTITY = {"uom"}
SPLIT_ALL = {"metric", "measure", "kpi", "indicator", "parameter"}
MEASURE_NAMES = {"value", "reading", "measurement", "result"}

GOOD_DATES = {"order", "transaction", "invoice", "sales", "payment", "posting", "period", "event"}
GOOD_DATES |= {"rental", "snapshot", "reading", "visit", "booking", "purchase", "raised", "opened"}
WEAK_DATES = {
    "birth", "hire", "hired", "launch", "signup", "joined", "modified", "updated", "update", "due",
    "expiry", "required", "last", "ship", "shipped", "delivery", "delivered", "closed", "end",
    "return", "valid", "completed", "registration", "born", "discontinued", "approved",
}  # fmt: skip

# When a row was stored, not when something happened.
BOOKKEEPING_DATES = {
    "update",
    "updated",
    "modified",
    "loaded",
    "inserted",
    "synced",
    "birth",
    "etl",
}

METRIC_SYNONYMS = {
    "revenue": ["sales", "turnover", "income"],
    "quantity": ["units", "units sold", "volume", "items sold"],
    "cost": ["costs", "cogs", "cost of goods"],
    "gross profit": ["profit", "earnings", "margin amount"],
    "gross margin": ["margin", "profit margin", "margin percent"],
    "freight": ["shipping", "shipping cost"],
    "target": ["goal", "plan"],
    "budget": ["plan"],
    "salary": ["pay", "payroll"],
    "downtime": ["stoppage"],
}
