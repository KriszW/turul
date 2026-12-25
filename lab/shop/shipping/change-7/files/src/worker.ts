import { bus } from "./bus";
import { OrderPlaced, printLabel } from "./labels";

export async function start(): Promise<void> {
  await bus.subscribe("orders.placed", async (event: OrderPlaced) => {
    const label = printLabel(event.orderId, event.buyerId);
    await bus.publish("shipping.labelled", { orderId: event.orderId, label });
  });
}
