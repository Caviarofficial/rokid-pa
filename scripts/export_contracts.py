import json
from pathlib import Path
from app.ports.protocol import Registration, Action, Receipt, DeviceInput
from app.ports.device import DeviceOutput, DeliveryResult

root = Path("contracts")
root.mkdir(exist_ok=True)
for model in [Registration, Action, Receipt, DeviceInput, DeviceOutput, DeliveryResult]:
    (root / (model.__name__ + ".schema.json")).write_text(
        json.dumps(model.model_json_schema(), ensure_ascii=False, indent=2) + "\n")
