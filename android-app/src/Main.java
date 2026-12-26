package tech.xinstar.lcs;

import android.app.*;
import android.content.*;
import android.graphics.*;
import android.net.Uri;
import android.os.*;
import android.provider.MediaStore;
import android.view.*;
import android.webkit.*;
import android.widget.*;
import java.io.*;
import java.util.*;
import org.json.JSONObject;

public class Main extends Activity {
    private static final String SITE = "https://localclipscribe.invalid";
    private WebView web;
    private WebMessagePort downloads;
    private ValueCallback<Uri[]> chooser;
    private Uri pending;
    private OutputStream stream;
    private long bytes;
    private String share;

    private boolean own(Uri u) {
        return SITE.equals(u.getScheme()+"://"+u.getEncodedAuthority());
    }
    private void toast(String message) {
        Toast.makeText(this,message,Toast.LENGTH_LONG).show();
    }
    @Override public void onCreate(Bundle saved) {
        super.onCreate(saved);
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.rgb(24,120,101));
        root.setOnApplyWindowInsetsListener((v,w)->{
            v.setPadding(w.getSystemWindowInsetLeft(),w.getSystemWindowInsetTop(),
                         w.getSystemWindowInsetRight(),w.getSystemWindowInsetBottom());
            return w;
        });
        web = new WebView(this);
        root.addView(web);
        setContentView(root);
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web,false);
        if(Intent.ACTION_SEND.equals(getIntent().getAction())) {
            String text=getIntent().getStringExtra(Intent.EXTRA_TEXT);
            if(text!=null && text.length()<=8192) share=text;
        }
        web.setWebViewClient(new WebViewClient(){
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest req){
                Uri u=req.getUrl();
                if(own(u)) return false;
                if(req.isForMainFrame() && req.hasGesture() && "https".equals(u.getScheme())){
                    try { startActivity(new Intent(Intent.ACTION_VIEW,u)); }
                    catch(ActivityNotFoundException e){toast("未找到浏览器");}
                }
                return true;
            }
            @Override public void onReceivedError(WebView v,WebResourceRequest req,WebResourceError e){
                if(req.isForMainFrame()) offline();
            }
            @Override public void onReceivedHttpError(WebView v,WebResourceRequest req,WebResourceResponse r){
                if(req.isForMainFrame() && r.getStatusCode()>=500) offline();
            }
            @Override public void onPageFinished(WebView v,String url){
                if(!url.startsWith(SITE+"/")) return;
                CookieManager.getInstance().flush();
                // Only the trusted top-level page receives the download channel.
                WebMessagePort[] ports=v.createWebMessageChannel();
                if(downloads!=null)downloads.close();
                downloads=ports[0];
                downloads.setWebMessageCallback(new WebMessagePort.WebMessageCallback(){
                    @Override public void onMessage(WebMessagePort port, WebMessage message){
                        receive(message.getData());
                    }
                });
                v.evaluateJavascript("(function(){if(window.lcsInstalled)return;window.lcsInstalled=true;"
                  +"window.addEventListener('message',function(e){if(e.data!=='lcs-init'||!e.ports[0])return;"
                  +"const p=e.ports[0],blobs=new Map(),make=URL.createObjectURL.bind(URL),drop=URL.revokeObjectURL.bind(URL);let busy=false;URL.createObjectURL=b=>{let u=make(b);blobs.set(u,b);return u};URL.revokeObjectURL=u=>{blobs.delete(u);drop(u)};"
                  +"document.addEventListener('click',async function(ev){let a=ev.target.closest('a[download]');"
                  +"if(!a||!a.href.startsWith('blob:'))return;ev.preventDefault();if(busy)return;busy=true;"
                  +"try{let b=blobs.get(a.href)||await (await fetch(a.href)).blob();p.postMessage('N'+a.download);"
                  +"for(let i=0;i<b.size;i+=98304){let r=new FileReader();let s=await new Promise((ok,no)=>{"
                  +"r.onload=()=>ok(r.result);r.onerror=no;r.readAsDataURL(b.slice(i,i+98304))});"
                  +"p.postMessage('D'+s.split(',')[1])}p.postMessage('E')}catch{p.postMessage('X')}finally{busy=false}},true);"
                  +"},false);const click=HTMLAnchorElement.prototype.click;HTMLAnchorElement.prototype.click=function(){"
                  +"if(!this.isConnected&&this.download&&this.href.startsWith('blob:')){document.body.append(this);click.call(this);this.remove()}else click.call(this)};})()",
                  ignored -> v.postWebMessage(new WebMessage("lcs-init",new WebMessagePort[]{ports[1]}),Uri.parse(SITE)));
                if(share!=null){
                    v.evaluateJavascript("(()=>{let n=0;const t=setInterval(()=>{const a=document.querySelector('.linkSource textarea');"
                      +"if(a&&!a.value){Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(a,"
                      +JSONObject.quote(share)+");a.dispatchEvent(new Event('input',{bubbles:true}));clearInterval(t)}if(++n>600)clearInterval(t)},500)})()",null);
                    share=null;
                }
            }
        });
        web.setWebChromeClient(new WebChromeClient(){
            @Override public boolean onShowFileChooser(WebView v,ValueCallback<Uri[]> cb,FileChooserParams params){
                if(chooser!=null) chooser.onReceiveValue(null);
                chooser=cb;
                Intent i=new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                    .setType("*/*").putExtra(Intent.EXTRA_ALLOW_MULTIPLE,params.getMode()==FileChooserParams.MODE_OPEN_MULTIPLE);
                try {startActivityForResult(i,7);}
                catch(ActivityNotFoundException e){chooser=null;cb.onReceiveValue(null);toast("未找到文件选择器");}
                return true;
            }
        });
        web.loadUrl(SITE+"/");
    }
    private boolean showing;
    private void offline(){
        if(showing||isFinishing())return;
        showing=true;
        new AlertDialog.Builder(this).setTitle("暂时无法连接网站")
            .setMessage("请检查网络和网站运行状态，再重新连接。")
            .setPositiveButton("重试",(d,i)->web.loadUrl(SITE+"/"))
            .setNegativeButton("关闭",(d,i)->finish()).setCancelable(false)
            .setOnDismissListener(d->showing=false).show();
    }
    @Override protected void onActivityResult(int request,int code,Intent data){
        super.onActivityResult(request,code,data);
        if(request!=7||chooser==null)return;
        ArrayList<Uri> selected=new ArrayList<>();
        if(code==RESULT_OK && data!=null){
            ClipData clip=data.getClipData();
            if(clip!=null) for(int i=0;i<clip.getItemCount();i++) selected.add(clip.getItemAt(i).getUri());
            else selected.add(data.getData());
        }
        selected.removeIf(u->u==null||!"content".equals(u.getScheme()));
        chooser.onReceiveValue(selected.isEmpty()?null:selected.toArray(new Uri[0]));
        chooser=null;
    }
    private void receive(String s){
        ContentResolver cr=getContentResolver();
        try {
            if(s.startsWith("N")){
                discard();
                String name=s.substring(1).replaceAll("[\\\\/\\p{Cntrl}]","_");
                if(!name.toLowerCase(Locale.ROOT).matches(".+\\.(txt|md|srt|zip|m4a|wav|vtt|json)"))throw new IOException();
                ContentValues values=new ContentValues();
                values.put("_display_name",name);
                values.put(MediaStore.MediaColumns.RELATIVE_PATH,android.os.Environment.DIRECTORY_DOWNLOADS+"/");
                values.put("is_pending",1);
                pending=cr.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI,values);
                stream=cr.openOutputStream(pending);
                bytes=0;
            }else if(s.startsWith("D")&&stream!=null){
                byte[] chunk=android.util.Base64.decode(s.substring(1),0);
                if((bytes+=chunk.length)>536870912L)throw new IOException();
                stream.write(chunk);
            }else if(s.equals("E")&&stream!=null&&bytes>0){
                stream.close();stream=null;
                ContentValues values=new ContentValues();values.put("is_pending",0);
                if(cr.update(pending,values,null,null)!=1)throw new IOException();
                pending=null;toast("已保存到下载目录");
            }else if(stream!=null||s.equals("X"))throw new IOException();
        }catch(Exception e){discard();toast("保存失败，请检查空间和文件格式");}
    }
    private void discard(){
        if(stream!=null)try{stream.close();}catch(IOException ignored){}
        stream=null;
        if(pending!=null)try{getContentResolver().delete(pending,null,null);}catch(RuntimeException ignored){}
        pending=null;
    }
    @Override public void onBackPressed(){if(web.canGoBack())web.goBack();else super.onBackPressed();}
    @Override protected void onDestroy(){if(downloads!=null)downloads.close();discard();if(chooser!=null)chooser.onReceiveValue(null);web.destroy();super.onDestroy();}
}
