export interface OrderPlaced {
  orderId: string;
  buyerId: string;
}

export function printLabel(orderId: string, customerId: string): string {
  return `${orderId}/${customerId}`;
}
