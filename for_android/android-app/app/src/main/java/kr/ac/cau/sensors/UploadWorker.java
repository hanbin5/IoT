package kr.ac.cau.sensors;

import android.content.*;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import androidx.work.*;
import java.net.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import org.json.*;

/** One serialized sender shared by the live service and durable background retries. */
public class UploadWorker extends Worker {
    public UploadWorker(Context c,WorkerParameters p){super(c,p);}
    static void schedule(Context c,String session,boolean finalPass){
        OneTimeWorkRequest job=new OneTimeWorkRequest.Builder(UploadWorker.class)
            .setInputData(new Data.Builder().putString("session",session).build())
            .setConstraints(new Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()).build();
        WorkManager.getInstance(c).enqueueUniqueWork("upload-"+session,
            finalPass?ExistingWorkPolicy.APPEND_OR_REPLACE:ExistingWorkPolicy.KEEP,job);
    }
    static synchronized boolean sendPending(Context context,String session,int limit){
        SQLiteDatabase db=Recordings.open(context).getWritableDatabase();
        SharedPreferences prefs=context.getSharedPreferences("settings",0);
        for(int batch=0;batch<limit;batch++){
            if(Thread.currentThread().isInterrupted())return false;
            try {
                long id;String payload,device,meta,url;
                // Close cursors before network I/O: collecting and deleting remain responsive.
                try(Cursor row=db.rawQuery("SELECT b.id,b.payload,t.device,t.meta,t.url FROM batches b JOIN sessions t ON b.s=t.s WHERE b.s=? AND b.sent=0 ORDER BY b.id LIMIT 1",new String[]{session})){
                    if(!row.moveToFirst())return true;
                    id=row.getLong(0);payload=row.getString(1);device=row.getString(2);meta=row.getString(3);url=row.getString(4);
                }
                if(url==null||url.trim().isEmpty())return true;
                long queued;
                try(Cursor c=db.rawQuery("SELECT COUNT(*) FROM batches WHERE s=? AND sent=0",new String[]{session})){c.moveToFirst();queued=c.getLong(0);}
                JSONObject body=new JSONObject().put("batchId",id).put("sessionId",session).put("deviceId",device)
                    .put("meta",new JSONObject(meta)).put("payload",new JSONArray(payload)).put("queuedBatches",queued);
                HttpURLConnection conn=(HttpURLConnection)new URL(url).openConnection();
                try{
                    conn.setRequestMethod("POST");conn.setDoOutput(true);conn.setConnectTimeout(2500);conn.setReadTimeout(5000);
                    conn.setRequestProperty("Content-Type","application/json");
                    byte[] bytes=body.toString().getBytes(StandardCharsets.UTF_8);conn.setFixedLengthStreamingMode(bytes.length);
                    try(OutputStream out=conn.getOutputStream()){out.write(bytes);}
                    if(conn.getResponseCode()!=200)throw new IOException("HTTP "+conn.getResponseCode());
                    try(BufferedReader in=new BufferedReader(new InputStreamReader(conn.getInputStream(),StandardCharsets.UTF_8))){
                        JSONObject reply=new JSONObject(in.readLine());
                        if(!reply.optBoolean("ok")||reply.isNull("session"))throw new IOException("서버 수신 확인 실패");
                    }
                    db.execSQL("UPDATE batches SET sent=1 WHERE id=? AND s=?",new Object[]{id,session});
                    prefs.edit().putString("uploadState","노트북 전송 완료 · 대기 "+Math.max(0,queued-1)+"묶음").apply();
                }finally{conn.disconnect();}
            }catch(Exception ex){prefs.edit().putString("uploadState","연결 지연 · 휴대폰 저장 유지 / 재전송 대기 · "+ex.getMessage()).apply();return false;}
        }
        return false; // More work may remain; durable worker will retry.
    }
    @Override public Result doWork(){
        String s=getInputData().getString("session");
        if(s==null)return Result.failure();
        return sendPending(getApplicationContext(),s,256)?Result.success():Result.retry();
    }
}
