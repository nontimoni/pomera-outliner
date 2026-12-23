"""Run python3 -B tests/saf/run.py from mobile with a JDK or a JRE and ECJ_JAR.

Exercise the real SyncFolder and RevisionZip against a temporary local directory.
The test doubles model only the API calls needed by the adapter. The mock JSON
container prints Java collections, so this checks storage behavior, not JSON
encoding, Android's picker UI, WebView callbacks or actual device permissions.
"""
import os
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory


HERE = Path(__file__).resolve().parent
APP = HERE.parents[1] / "android/src/jp/nontimoni/pomera/mobile"

# Write API doubles only into the temporary compilation tree. None are APK sources.
STUBS = {
    "Uri.java": r"""
package android.net;
public final class Uri {
 String text;
 private Uri(String text) { this.text=text; }
 public String toString() { return text; }
 public static Uri parse(String text) { return new Uri(text); }
 public String getAuthority() { return text.split("/")[2]; }
 public boolean equals(Object o) { return o instanceof Uri && o.toString().equals(text); }
 public int hashCode(){return text.hashCode();}
 public String[] parts(){return text.split("\\|");}
}
""",
    "DocumentsContract.java": r"""
package android.provider;
import android.content.ContentResolver;
import android.net.Uri;
import java.io.*;
import java.nio.file.*;
public class DocumentsContract {
 public static class Document {
   public static final int FLAG_DIR_SUPPORTS_CREATE=4;
   public static final String COLUMN_DOCUMENT_ID="id",COLUMN_DISPLAY_NAME="name",COLUMN_MIME_TYPE="type", COLUMN_FLAGS="flags",MIME_TYPE_DIR="dir";
 }
 public static final String EXTRA_LOADING="loading",EXTRA_ERROR="error";
 public static boolean isTreeUri(Uri uri){return uri.parts()[0].endsWith("/tree"); }
 public static String getTreeDocumentId(Uri tree){return tree.parts()[1];}
 public static Uri buildTreeDocumentUri(String authority,String id){return Uri.parse("content://"+authority+"/tree|"+id);}
 public static Uri buildDocumentUriUsingTree(Uri tree,String id){return Uri.parse(tree.parts()[0]+"|"+tree.parts()[1]+"|"+id);}
 public static Uri buildChildDocumentsUriUsingTree(Uri tree,String id){return Uri.parse(buildDocumentUriUsingTree(tree,id)+"|children");}
 public static String getDocumentId(Uri doc){return doc.parts()[2];}
 public static Uri createDocument(ContentResolver r,Uri parent,String mime,String name)throws IOException {
  Uri at=buildDocumentUriUsingTree(parent,getDocumentId(parent)+"/"+name);
  Path p=r.path(at);
  if(mime.equals("dir")) Files.createDirectory(p);else Files.createFile(p);
  return at;
 }
 public static Uri renameDocument(ContentResolver r,Uri old,String name)throws IOException{
  Uri at=buildDocumentUriUsingTree(old,getDocumentId(old).substring(0,getDocumentId(old).lastIndexOf('/')+1)+name);
  if(r.failRename) throw new IOException();
  Files.move(r.path(old),r.path(at));return at;
 }
 public static void deleteDocument(ContentResolver r,Uri uri)throws IOException {
  if(!r.path(uri).toString().endsWith(".tmp"))throw new AssertionError("deleted a non-temporary");
  Files.delete(r.path(uri));
 }
}
""",
    "ContentResolver.java": r"""
package android.content;
import android.database.Cursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import java.io.*;
import java.nio.file.*;
import java.util.*;
public class ContentResolver {
 public Map<Uri,UriPermission> grants=new HashMap<>();
 public boolean failRename;
 public Path path(Uri at) {
  if(!at.parts()[2].startsWith(at.parts()[1]))throw new AssertionError("outside tree");
  return Paths.get(at.parts()[2].split(":")[1]);
 }
 public void takePersistableUriPermission(Uri u,int flags) {grants.put(u,new UriPermission(u));}
 public void releasePersistableUriPermission(Uri u,int flags) {if(grants.remove(u)==null)throw new SecurityException();}
 public Collection<UriPermission> getPersistedUriPermissions(){return grants.values();}
 public Cursor query(Uri at,String[] keys,String x,String[] more,String y){
  Path p=path(at);
  if(!Files.isDirectory(p)) throw new SecurityException();
  return new Cursor(at.parts().length==4?p.toFile().listFiles():new File[]{p.toFile()},keys);
 }
 public InputStream openInputStream(Uri at)throws IOException {return Files.newInputStream(path(at));}
 public ParcelFileDescriptor openFileDescriptor(Uri at,String mode) throws IOException {
  if(!path(at).toString().endsWith(".tmp"))throw new AssertionError("write outside staging");
  return new ParcelFileDescriptor(path(at).toFile());
 }
}
""",
    "Cursor.java": r"""
package android.database;
import java.io.*;
public class Cursor implements AutoCloseable {
 private File[] files;
 private String[] keys;
 private int i=-1;
 public Cursor(File[] files,String[] keys){this.files=files;this.keys=keys;}
 public Cursor getExtras(){return this;}
 public boolean getBoolean(String key){return false;}
 public boolean containsKey(String key){return false;}
 public boolean moveToFirst(){i=-1;return moveToNext();}
 public boolean moveToNext(){return ++i<files.length;}
 public String getString(int n){
  if(keys[n].equals("name"))return files[i].getName();
  if(keys[n].equals("id"))return "primary:"+files[i].toString();
  return files[i].isDirectory()?"dir":"file";
 }
 public int getInt(int n){return 4;}
 public void close(){}
}
""",
    "SharedPreferences.java": r"""
package android.content;
public class SharedPreferences {
 private String value;
 public String getString(String k,String d){return value==null?d:value;}
 public SharedPreferences edit(){return this;}
 public SharedPreferences putString(String k,String v){value=v;return this;}
 public SharedPreferences remove(String k){value=null;return this;}
 public boolean commit(){return true;}
}
""",
    "Context.java": r"""
package android.content;
public class Context {
 public static final int MODE_PRIVATE=0;
 public ContentResolver resolver=new ContentResolver();
 public SharedPreferences pref=new SharedPreferences();
 public ContentResolver getContentResolver(){return resolver;}
 public SharedPreferences getSharedPreferences(String k,int m){return pref;}
}
""",
    "Intent.java": r"""
package android.content;
public class Intent {
 public static final int FLAG_GRANT_READ_URI_PERMISSION=1,FLAG_GRANT_WRITE_URI_PERMISSION=2,FLAG_GRANT_PERSISTABLE_URI_PERMISSION=4,FLAG_GRANT_PREFIX_URI_PERMISSION=8;
 public static final String ACTION_OPEN_DOCUMENT_TREE="tree",EXTRA_LOCAL_ONLY="local";
 public Intent(String s){}
 public Intent putExtra(String s,boolean b){return this;}
 public Intent addFlags(int flags){return this;}
}
""",
    "UriPermission.java": r"""
package android.content;
import android.net.Uri;
public class UriPermission {
 private Uri uri;
 public UriPermission(Uri uri){this.uri=uri;}
 public Uri getUri(){return uri;}
 public boolean isReadPermission(){return true;}
 public boolean isWritePermission(){return true;}
}
""",
    "ParcelFileDescriptor.java": r"""
package android.os;
import java.io.*;
public class ParcelFileDescriptor {
 File file;
 public ParcelFileDescriptor(File file){this.file=file;}
 public static class AutoCloseOutputStream extends FileOutputStream {
  public AutoCloseOutputStream(ParcelFileDescriptor p)throws IOException{super(p.file);}
 }
}
""",
    "SystemClock.java": r"""
package android.os;
public class SystemClock {public static long elapsedRealtime(){return System.currentTimeMillis();}}
""",
    "JSONObject.java": r"""
package org.json;
import java.util.*;
public class JSONObject {
 private Map<String,Object> map=new LinkedHashMap<>();
 public Object opt(String k){return map.get(k);}
 public String optString(String k){return String.valueOf(map.get(k));}
 public String getString(String k)throws JSONException{if(!map.containsKey(k))throw new JSONException();return optString(k);}
 public JSONObject put(String k,Object v)throws JSONException{map.put(k,v);return this;}
 public String toString(){return map.toString();}
 public static String quote(String s){return "\""+s+"\"";}
}
""",
    "JSONArray.java": r"""
package org.json;
import java.util.*;
public class JSONArray {
 private List<Object> items=new ArrayList<>();
 public JSONArray(){}
 public JSONArray(Collection<?> c){items.addAll(c);}
 public JSONArray put(String s){items.add(s);return this;}
 public String toString(){return items.toString();}
}
""",
    "JSONException.java": r"""
package org.json;
public class JSONException extends Exception {
 private static final long serialVersionUID=1;
}
""",
}


def main():
    compiler = ["javac"]
    if os.getenv("ECJ_JAR"):
        compiler = ["java", "-jar", str(Path(os.environ["ECJ_JAR"]).resolve()), "-1.8"]
    with TemporaryDirectory(prefix="pomera-saf-") as directory:
        work = Path(directory)
        (work / "exchange").mkdir()
        (work / "classes").mkdir()
        for name, source in STUBS.items():
            (work / name).write_text(source, encoding="utf-8")
        sources = [APP / "SyncFolder.java", APP / "RevisionZip.java", HERE / "SyncFolderTest.java"]
        run([*compiler, "-proc:none", "-encoding", "UTF-8", "-d", "classes",
             *sources, *sorted(work.glob("*.java"))], cwd=work, check=True)
        run(["java", "-cp", "classes", "jp.nontimoni.pomera.mobile.SyncFolderTest"],
            cwd=work, check=True)


if __name__ == "__main__":
    main()
