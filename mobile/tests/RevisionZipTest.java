package jp.nontimoni.pomera.mobile;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.Arrays;

/** Host-side driver for zip_compat.py. Run with -ea. */
public final class RevisionZipTest {
    private static String id(Path path) {
        return path.getParent().getFileName().toString();
    }

    private static String rev(Path path) {
        return path.getFileName().toString().replace(".pmsync", "");
    }

    private static String[] read(Path path) throws IOException {
        return RevisionZip.read(Files.newInputStream(path), id(path), rev(path));
    }

    private static void refuseWrite(Path path, String manifest, String payload) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        try {
            RevisionZip.write(out, id(path), rev(path), manifest, payload);
            throw new AssertionError("Invalid write succeeded");
        } catch (RevisionZip.Invalid expected) {
            assert out.size() == 0;
        }
    }

    public static void main(String[] args) throws IOException {
        Path archive = Paths.get(args[1]);
        Path header = Paths.get("manifest.json");
        Path body = Paths.get("document.json");
        switch (args[0]) {
            case "read":
                String[] pair = read(archive);
                Files.write(header, pair[0].getBytes(StandardCharsets.UTF_8));
                Files.write(body, pair[1].getBytes(StandardCharsets.UTF_8));
                break;
            case "write":
                String manifest = new String(Files.readAllBytes(header), StandardCharsets.UTF_8);
                String payload = new String(Files.readAllBytes(body), StandardCharsets.UTF_8);
                refuseWrite(archive, manifest + " ", payload);
                refuseWrite(archive, manifest, payload + " ");
                refuseWrite(archive, manifest, "\uD800");
                RevisionZip.write(Files.newOutputStream(archive), id(archive), rev(archive), manifest, payload);
                assert Arrays.equals(read(archive), new String[]{manifest, payload});
                break;
            case "skip":
                assert read(archive) == null;
                break;
            case "reject":
                for (int i = 1; i < args.length; i++) {
                    try {
                        read(Paths.get(args[i]));
                        throw new AssertionError("Invalid archive accepted: " + args[i]);
                    } catch (RevisionZip.Invalid expected) {
                        // Other exceptions, including unchecked parser failures, fail the test.
                    }
                }
                break;
            default:
                throw new AssertionError("Unknown test");
        }
    }
}
