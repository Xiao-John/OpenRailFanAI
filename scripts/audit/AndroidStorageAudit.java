import java.nio.file.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.*;
import org.json.*;
import org.openrailfanai.app.*;

public class AndroidStorageAudit {
    public static void main(String[] args) throws Exception {
        Path folder = Files.createTempDirectory("orfa-storage-audit-");
        try {
            ConversationStore conversations = new ConversationStore(folder.toFile(), true);
            MainSettingsRepository settings = new MainSettingsRepository(folder.toFile(), true);
            String id = conversations.create().getId();
            CyclicBarrier start = new CyclicBarrier(2);
            var failures = new CopyOnWriteArrayList<String>();
            int writes = 80;
            AtomicInteger acknowledged = new AtomicInteger();
            Thread messages = new Thread(() -> {
                try { start.await(); } catch (Exception error) { throw new RuntimeException(error); }
                for (int i = 0; i < writes; i++) {
                    try {
                        conversations.addUser(id, "FIXTURE_MESSAGE_" + i, null);
                        acknowledged.incrementAndGet();
                    } catch (Exception error) { failures.add(error.getClass().getSimpleName()); }
                }
            });
            Thread themes = new Thread(() -> {
                try { start.await(); } catch (Exception error) { throw new RuntimeException(error); }
                for (int i = 0; i < writes; i++) {
                    try { settings.setTheme(i % 2 == 0 ? "light" : "dark"); }
                    catch (Exception error) { failures.add(error.getClass().getSimpleName()); }
                }
            });
            messages.start(); themes.start(); messages.join(); themes.join();
            int stored = conversations.all().stream().filter(c -> c.getId().equals(id)).findFirst().map(c -> c.getMessages().size()).orElse(0);
            System.out.println(new JSONObject().put("message_writes_acknowledged", acknowledged.get()).put("messages_retained", stored).put("attempted", writes).put("write_exceptions", failures.size()).put("exception_types", new HashSet<>(failures)).toString(2));
        } finally {
            try (var paths = Files.walk(folder)) {
                paths.sorted(Comparator.reverseOrder()).forEach(p -> { try { Files.deleteIfExists(p); } catch (Exception ignored) {} });
            }
        }
    }
}
