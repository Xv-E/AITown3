import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.net.URL;
import java.net.URLClassLoader;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.jar.JarFile;

/**
 * 常驻的 ENHSP：JVM 只起一次，之后每一行请求就是一次 ENHSP 的命令行参数（用 TAB 分开），
 * 在同一个 JVM 里调用 ENHSP 的 main。启动开销（约 0.3 秒）只付一次，之后每次求解十几到几十毫秒。
 *
 * 协议（stdout，一行一条）：
 *   启动好了：READY
 *   每个请求：DONE \t 毫秒 \t ok | error 原因 \t ENHSP 输出的最后一段（只给出错时看）
 * 计划由 ENHSP 写到请求里 -sp 指定的文件。ENHSP 自己的输出不进 stdout，不会弄乱协议。
 *
 * ENHSP 有静态状态，解过一个问题会影响下一个（不同的问题连着解会解错）。所以每次求解用一个新的
 * 类加载器重新加载 ENHSP 自己的类：它的静态状态每次都是新的，JVM 仍然只起一次。
 * 它用的第三方库（guava、antlr、fastutil……，没有状态、又大）放在共享的类加载器里，只装一次，JIT 也留着；
 * ENHSP 自己的 PDDL 解析器（libs/JPddl_.jar）跟 enhsp.jar 一起每次重新装（它也有状态，还要用 enhsp.jar 里的类）。
 * 用法：java -cp <本目录> EnhspServer <enhsp.jar>
 */
public class EnhspServer {
    public static void main(String[] argv) throws Exception {
        PrintStream proto = new PrintStream(System.out, true, StandardCharsets.UTF_8);
        PrintStream err = System.err;
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        File jar = new File(argv[0]);
        List<URL> mine = new ArrayList<>();
        List<URL> shared = new ArrayList<>();
        mine.add(jar.toURI().toURL());
        for (URL u : libraries(jar)) {
            (u.getPath().contains("JPddl") ? mine : shared).add(u);
        }
        URL[] own = mine.toArray(new URL[0]);
        ClassLoader parent = new URLClassLoader(shared.toArray(new URL[0]), ClassLoader.getPlatformClassLoader());
        new URLClassLoader(own, parent).loadClass("main").getMethod("main", String[].class);  // 起得来才 READY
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
            try (URLClassLoader fresh = new URLClassLoader(own, parent)) {
                Method enhsp = fresh.loadClass("main").getMethod("main", String[].class);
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

    /** enhsp.jar 清单里 Class-Path 列的 libs/*.jar。 */
    private static URL[] libraries(File jar) throws Exception {
        List<URL> urls = new ArrayList<>();
        try (JarFile jf = new JarFile(jar)) {
            String cp = jf.getManifest().getMainAttributes().getValue("Class-Path");
            if (cp != null) {
                for (String part : cp.trim().split("\\s+")) {
                    urls.add(new File(jar.getParentFile(), part).toURI().toURL());
                }
            }
        }
        return urls.toArray(new URL[0]);
    }

    private static String clean(String s) {
        return s.replace('\t', ' ').replace('\r', ' ').replace('\n', ' ');
    }
}
