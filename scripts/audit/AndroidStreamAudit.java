import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.*;
import kotlin.Unit;
import org.json.JSONObject;
import org.openrailfanai.app.*;

public class AndroidStreamAudit {
    public static void main(String[] args) throws Exception {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        var paths = new ArrayList<String>();
        server.createContext("/", exchange -> {
            String path = exchange.getRequestURI().getPath();
            paths.add(path);
            exchange.getRequestBody().readAllBytes();
            String text = path.equals("/api/sessions") ? "{\"supported_client_capabilities\":[]}" :
                path.equals("/api/agent/run") ? "{\"handled\":true,\"answer\":\"FILE_HANDLER_ONLY\",\"files\":[],\"usage\":{}}" :
                "data: {\"type\":\"answer\",\"delta\":\"PARTIAL_ANSWER_WITHOUT_DONE\"}\n\n";
            byte[] bytes = text.getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().set("Content-Type", path.endsWith("stream") ? "text/event-stream" : "application/json");
            exchange.sendResponseHeaders(200, bytes.length);
            exchange.getResponseBody().write(bytes);
            exchange.close();
        });
        server.start();
        try {
            var repository = new ChatRepository("http://127.0.0.1:" + server.getAddress().getPort(), null);
            var request = new ChatStreamRequest("普通查询", List.of(), "audit-chat", null, null, List.of(), null, "off", List.of(), false, null, null);
            var outcome = repository.stream(request, event -> Unit.INSTANCE);
            var state = new ChatStateMachine();
            state.begin("普通查询", "fixture", false);
            state.complete("fixture", outcome);
            JSONObject result = new JSONObject();
            result.put("partial_sse", new JSONObject().put("answer", outcome.getAnswer()).put("error", outcome.getError() == null ? JSONObject.NULL : outcome.getError()).put("phase", state.getState().getPhase().toString()));
            paths.clear();
            var exportRequest = new ChatStreamRequest("导出上海局 CR400BF 动车组档案为CSV", List.of(), "audit-chat", null, null, List.of(), null, "off", List.of(), false, null, null);
            var export = repository.stream(exportRequest, event -> Unit.INSTANCE);
            result.put("database_export_routing", new JSONObject().put("paths", paths).put("intent", export.getIntent()).put("answer", export.getAnswer()));
            System.out.println(result.toString(2));
        } finally {
            server.stop(0);
        }
    }
}
