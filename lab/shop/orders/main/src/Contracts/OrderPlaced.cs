namespace Shop.Orders.Contracts;

public record OrderPlaced(string OrderId, string CustomerId, long TotalCents);
