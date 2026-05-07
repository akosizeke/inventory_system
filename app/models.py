from dataclasses import dataclass, field

from .config import get_industry_config


@dataclass
class InventoryItem:
    sku: str
    name: str
    quantity: int
    industry: str = "retail"
    attributes: dict = field(default_factory=dict)
    stock_history: list = field(default_factory=list)

    @property
    def dynamic_attributes(self):
        return self.attributes

    @classmethod
    def from_record(cls, record):
        return cls(
            sku=record["sku"],
            name=record["name"],
            quantity=record["quantity"],
            industry=record.get("industry", "retail"),
            attributes=record.get("attributes", {}),
            stock_history=record.get("stock_history", []),
        )

    def to_dict(self):
        return {
            "sku": self.sku,
            "name": self.name,
            "industry": self.industry,
            "quantity": self.quantity,
            "attributes": self.attributes,
            "stock_history": self.stock_history,
        }


class InventorySystem:
    def __init__(self, database):
        self.database = database

    def add_item(self, sku, name, industry, quantity, attributes=None, user="system"):
        if self.database.get_item_by_sku(sku, include_history=False):
            raise ValueError("SKU already exists.")
        record = self.database.create_item(
            sku=sku,
            name=name,
            industry=industry,
            quantity=quantity,
            attributes=attributes or {},
            user=user,
        )
        return InventoryItem.from_record(record)

    def edit_item(self, old_sku, sku, name, industry, quantity, attributes=None, user="system"):
        record = self.database.update_item(
            old_sku=old_sku,
            new_sku=sku,
            name=name,
            industry=industry,
            quantity=quantity,
            attributes=attributes or {},
            user=user,
        )
        if not record:
            return None
        return InventoryItem.from_record(record)

    def delete_item(self, sku, user="system"):
        record = self.database.delete_item(sku, user=user)
        if not record:
            return None
        return InventoryItem.from_record(record)

    def record_sale(self, sku, quantity, user="system"):
        item = self.database.get_item_by_sku(sku, include_history=False)
        if not item:
            return None
        if quantity <= 0:
            raise ValueError("Sale quantity must be greater than zero.")
        if quantity > item["quantity"]:
            raise ValueError("Sale quantity cannot exceed current stock.")

        updated = self.database.update_quantity(
            sku=sku,
            new_quantity=item["quantity"] - quantity,
            user=user,
            action="SALE",
        )
        return InventoryItem.from_record(updated)

    def get_stock_report(self):
        report = []
        for item in self.database.list_items():
            config = get_industry_config(item["industry"])
            threshold = config["reorder_threshold"]
            row = dict(item)
            row["reorder_threshold"] = threshold
            row["status"] = "LOW" if item["quantity"] <= threshold else "OK"
            report.append(row)
        return report
