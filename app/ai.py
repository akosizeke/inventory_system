from collections import defaultdict
from datetime import datetime
from math import ceil

import numpy as np
from sklearn.linear_model import LinearRegression

from .config import get_industry_config


class InventoryAI:
    def __init__(self, database):
        self.database = database

    def forecast_demand(self, sku, days=None):
        item = self.database.get_item_by_sku(sku, include_history=False)
        if not item:
            return None

        config = get_industry_config(item["industry"])
        forecast_days = days or config["forecast_days"]
        sales = self.database.get_sales_history(item["id"])
        daily_sales = self._daily_sales(sales)

        if not daily_sales:
            daily_average = 0.0
            predicted_total = 0.0
        elif len(daily_sales) == 1:
            daily_average = float(next(iter(daily_sales.values())))
            predicted_total = daily_average * forecast_days
        else:
            ordered_dates = sorted(daily_sales.keys())
            x = np.arange(len(ordered_dates)).reshape(-1, 1)
            y = np.array([daily_sales[day] for day in ordered_dates], dtype=float)
            model = LinearRegression()
            model.fit(x, y)
            future_x = np.arange(len(ordered_dates), len(ordered_dates) + forecast_days).reshape(-1, 1)
            predictions = np.maximum(model.predict(future_x), 0)
            predicted_total = float(predictions.sum())
            daily_average = float(predictions.mean())

        return {
            "sku": sku,
            "forecast_days": forecast_days,
            "daily_forecast": round(daily_average, 2),
            "predicted_demand": round(predicted_total, 2),
            "history_points": len(daily_sales),
        }

    def recommend_reorder(self, sku):
        item = self.database.get_item_by_sku(sku, include_history=False)
        if not item:
            return None

        config = get_industry_config(item["industry"])
        forecast = self.forecast_demand(sku, days=config["forecast_days"])
        predicted_demand = forecast["predicted_demand"]
        threshold = config["reorder_threshold"]
        projected_stock = item["quantity"] - predicted_demand
        should_reorder = projected_stock <= threshold
        suggested_order_qty = 0

        if should_reorder:
            suggested_order_qty = max(0, ceil(predicted_demand + threshold - item["quantity"]))

        return {
            "sku": item["sku"],
            "name": item["name"],
            "current_stock": item["quantity"],
            "forecast_days": config["forecast_days"],
            "predicted_demand": predicted_demand,
            "recommendation": "REORDER" if should_reorder else "NO_ACTION",
            "suggested_order_qty": suggested_order_qty,
            "reorder_threshold": threshold,
        }

    def detect_anomalies(self):
        anomalies = []
        for item in self.database.list_items():
            sales = self.database.get_sales_history(item["id"])
            daily_sales = self._daily_sales(sales)
            if len(daily_sales) < 3:
                continue

            sale_items = list(daily_sales.items())
            for index, (sale_date, units_sold) in enumerate(sale_items):
                baseline_values = [
                    value for other_index, (_, value) in enumerate(sale_items)
                    if other_index != index
                ]
                values = np.array(baseline_values, dtype=float)
                average = float(values.mean())
                std_dev = float(values.std())
                anomaly_threshold = max(average + (2 * std_dev), average * 2, 1)
                if units_sold > anomaly_threshold:
                    anomalies.append(
                        {
                            "sku": item["sku"],
                            "name": item["name"],
                            "date": sale_date,
                            "units_sold": units_sold,
                            "normal_daily_sales": round(average, 2),
                            "reason": "Sales are unusually higher than normal.",
                        }
                    )
        return sorted(anomalies, key=lambda row: (row["date"], row["units_sold"]), reverse=True)

    def optimize_stock(self):
        suggestions = []
        for item in self.database.list_items():
            config = get_industry_config(item["industry"])
            forecast = self.forecast_demand(item["sku"], days=config["forecast_days"])
            predicted_demand = forecast["predicted_demand"] if forecast else 0
            threshold = config["reorder_threshold"]
            optimal_stock = ceil(predicted_demand + threshold)
            current_stock = item["quantity"]

            if current_stock < optimal_stock:
                action = "INCREASE_STOCK"
                adjustment = optimal_stock - current_stock
                note = "Stock is below forecast demand plus safety threshold."
            elif current_stock > max(optimal_stock * 3, threshold * 3):
                action = "REDUCE_FUTURE_ORDERS"
                adjustment = current_stock - optimal_stock
                note = "Stock is much higher than forecast demand."
            else:
                action = "BALANCED"
                adjustment = 0
                note = "Stock level is near the suggested range."

            suggestions.append(
                {
                    "sku": item["sku"],
                    "name": item["name"],
                    "current_stock": current_stock,
                    "predicted_demand": predicted_demand,
                    "optimal_stock": optimal_stock,
                    "action": action,
                    "adjustment": adjustment,
                    "note": note,
                }
            )
        return suggestions

    def _daily_sales(self, sales):
        daily = defaultdict(int)
        for sale in sales:
            timestamp = datetime.fromisoformat(sale["timestamp"])
            daily[timestamp.date().isoformat()] += abs(sale["change"])
        return dict(daily)
