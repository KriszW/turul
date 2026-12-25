package shop.notifications;

public class Mailer {
    public void confirm(String customerId, String orderId) {
        System.out.println(customerId + orderId);
    }
}
