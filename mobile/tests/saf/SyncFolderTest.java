package jp.nontimoni.pomera.mobile;
import java.nio.file.*;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.*;
import android.content.*;
import android.net.Uri;
import android.provider.DocumentsContract;
import org.json.JSONObject;
public class SyncFolderTest {
    static final String ID="0123456789abcdef0123456789abcdef";
    static final Uri tree=DocumentsContract.buildTreeDocumentUri("com.android.externalstorage.documents","primary:exchange");
    static final Context ctx=new Context();
    static SyncFolder sync=new SyncFolder(ctx);
    static int checked;
    static String sha(String s) throws Exception{
      StringBuilder sb=new StringBuilder();for(byte n:MessageDigest.getInstance("SHA-256").digest(s.getBytes(StandardCharsets.UTF_8)))sb.append(String.format("%02x",n&255));return sb.toString();
    }
    static JSONObject req(String op)throws Exception{return new JSONObject().put("op",op).put("folder",tree.toString()).put("doc",ID);}
    static String run(JSONObject req){return sync.execute(req,Long.MAX_VALUE);}
    static void expect(String reply,String part){if(!reply.contains(part)) throw new AssertionError("Missing <"+part+"> from "+reply);checked++;}
    static void bad(String x){expect(x,"\"ok\":false");}
    static void good(String x){expect(x,"ok=true");}
    static void check(boolean b){if(!b)throw new AssertionError();checked++;}

    public static void main(String[] args)throws Exception{
        // Folder enrollment, persisted permissions and path validation.
        good(run(req("status")));
        bad(run(req("list")));
        bad(sync.choose(DocumentsContract.buildTreeDocumentUri("other.provider","primary:exchange"),3));
        bad(sync.choose(DocumentsContract.buildTreeDocumentUri(tree.getAuthority(),"primary:"),3));
        bad(sync.choose(DocumentsContract.buildTreeDocumentUri(tree.getAuthority(),"primary:exchange/../other"),3));
        bad(sync.choose(tree,1));
        check(ctx.resolver.grants.size()==0);
        good(sync.choose(tree,3));
        sync=new SyncFolder(ctx);
        expect(run(req("status")),"name=exchange");
        expect(run(req("list")),"files={}");
        bad(run(req("list").put("folder","else")));
        bad(sync.execute(req("list"),1L));
        String body="{\"text\":\"\\n🖋 日本語\"}";
        String manifest="{\"document_id\":\""+ID+"\",\"files\":{\"document.json\":{\"sha256\":\""+sha(body)+"\",\"size\":"+body.getBytes(StandardCharsets.UTF_8).length+"}},\"kind\":\"outline\",\"version\":1}";
        String rev=sha(manifest);
        JSONObject wr=req("write").put("rev",rev).put("manifest",manifest).put("payload",body);
        bad(run(req("read").put("rev","../"+rev)));
        bad(run(req("read").put("rev",rev).put("doc","../"+ID)));
        bad(run(req("read").put("rev",rev.toUpperCase(Locale.ROOT))));

        // Failed publishes leave no partial package. Repeating a successful write is idempotent.
        ctx.resolver.failRename=true;
        bad(run(wr));
        Path dir=Paths.get("exchange",ID);
        check(dir.toFile().list().length==0);
        ctx.resolver.failRename=false;
        good(run(wr));
        Path file=dir.resolve(rev+".pmsync");
        check(Files.isRegularFile(file));
        check(dir.toFile().list().length==1);
        long when=Files.getLastModifiedTime(file).toMillis();
        good(run(wr));
        check(Files.getLastModifiedTime(file).toMillis()==when);
        expect(run(req("read").put("rev",rev)),body);
        expect(run(req("list")),ID+"=["+rev+"]");
        Files.createFile(dir.resolve(".ignore.tmp"));
        Files.createFile(Paths.get("exchange",".stfolder"));
        expect(run(req("list")),ID+"=["+rev+"]");

        // One malformed package must not hide a different valid document.
        String other=ID.replace("f","9");
        Files.createDirectory(Paths.get("exchange",other));
        Files.createFile(Paths.get("exchange",other,"incomplete.pmsync"));
        String result=run(req("list"));
        expect(result,other+"=[invalid]");
        expect(result,ID+"=["+rev+"]");
        Files.write(file,new byte[]{1,2,3});
        bad(run(req("read").put("rev",rev)));
        bad(run(wr));
        check(Files.size(file)==3);

        // Preserve the previous grant when a replacement fails. Detect revocation.
        bad(sync.choose(DocumentsContract.buildTreeDocumentUri(tree.getAuthority(),"primary:missing"),3));
        check(ctx.resolver.grants.size()==1);
        expect(run(req("status")),"name=exchange");
        ctx.resolver.grants.clear();
        bad(run(req("status")));
        bad(run(req("list")));
        good(run(req("disconnect")));
        good(sync.choose(tree,3));
        good(run(req("disconnect")));
        check(ctx.resolver.grants.size()==0);
        bad(run(req("list")));
        System.out.println("Mock SAF passed "+checked+" checks.");
    }
}
