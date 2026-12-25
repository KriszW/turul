namespace Shop.Orders.Contracts;

public record OrderPlaced(string OrderId, string BuyerId, long TotalCents);
