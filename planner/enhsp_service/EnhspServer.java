import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;

/**
 * 常驻的 ENHSP：JVM 只起一次，之后每一行请求就是一次 ENHSP 的命令行参数（用 TAB 分开），
 * 在同一个 JVM 里调用 ENHSP 的 main。启动开销（约 0.3 秒）只付一次，之后每次求解十几到几十毫秒。
 *
 * 协议（stdout，一行一条）：
 *   启动好了：READY
 *   每个请求：DONE \t 毫秒 \t ok | error 原因 \t ENHSP 输出的最后一段（只给出错时看）
 * 计划由 ENHSP 写到请求里 -sp 指定的文件。ENHSP 自己的输出不进 stdout，不会弄乱协议。
 */
public class EnhspServer {
    public static void main(String[] argv) throws Exception {
        PrintStream proto = new PrintStream(System.out, true, StandardCharsets.UTF_8);
        PrintStream err = System.err;
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        Method enhsp = Class.forName("main").getMethod("main", String[].class);
        proto.println("READY");
        String line;
        while ((line = in.readLine()) != null) {
            if (line.isEmpty()) {
                continue;
            }
            String[] args = line.split("\t");
            ByteArrayOutputStream buf = new ByteArrayOutputStream();
            PrintStream captured = new PrintStream(buf, true, StandardCharsets.UTF_8);
            String status = "ok";
            long start = System.nanoTime();
            System.setOut(captured);
            System.setErr(captured);
            try {
                enhsp.invoke(null, (Object) args);
            } catch (InvocationTargetException e) {
                status = "error " + e.getCause();
            } catch (Throwable e) {
                status = "error " + e;
            } finally {
                System.setOut(proto);
                System.setErr(err);
            }
            long ms = (System.nanoTime() - start) / 1_000_000;
            String out = buf.toString(StandardCharsets.UTF_8);
            String tail = out.length() > 400 ? out.substring(out.length() - 400) : out;
            proto.println("DONE\t" + ms + "\t" + clean(status) + "\t" + clean(tail));
        }
    }

    private static String clean(String s) {
        return s.replace('\t', ' ').replace('\r', ' ').replace('\n', ' ');
    }
}
