export interface OrderPlaced {
  orderId: string;
  customerId: string;
}

export function printLabel(orderId: string, customerId: string): string {
  return `${orderId}/${customerId}`;
}
