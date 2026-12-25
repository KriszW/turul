namespace Shop.Orders;

public class OrderStore
{
    private readonly Database _database;

    public OrderStore(Database database)
    {
        _database = database;
    }

    public async Task<string> InsertAsync(string customerId, long totalCents)
    {
        using var transaction = await _database.BeginTransactionAsync();
        var id = Guid.NewGuid().ToString("n");
        await _database.ExecuteAsync("insert into orders values (@id)", id);
        await _database.ExecuteAsync("insert into order_totals values (@id)", id);
        await transaction.CommitAsync();
        return id;
    }

    public Task ChargeAsync(string gateway, string id)
    {
        return _database.ExecuteAsync("insert into charges values (@id)", gateway, id);
    }

    public Task<Order> FindAsync(string id)
    {
        return _database.SingleAsync("select * from orders where id = @id", id);
    }

    public Task SetStatusAsync(string id, string status)
    {
        return _database.ExecuteAsync("update orders set status = @status", id, status);
    }
}
