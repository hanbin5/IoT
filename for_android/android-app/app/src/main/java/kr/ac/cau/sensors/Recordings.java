package kr.ac.cau.sensors;

import android.content.*;
import android.database.Cursor;
import android.database.sqlite.*;
import org.json.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.zip.*;

final class Recordings extends SQLiteOpenHelper {
    private static Recordings instance;
    static synchronized Recordings open(Context c) {
        if (instance == null) instance = new Recordings(c.getApplicationContext());
        return instance;
    }
    private Recordings(Context c) { super(c,"recordings.db",null,2); setWriteAheadLoggingEnabled(true); }
    @Override public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE sessions(s TEXT PRIMARY KEY, device TEXT, meta TEXT, url TEXT)");
        db.execSQL("CREATE TABLE batches(id INTEGER PRIMARY KEY, s TEXT, payload TEXT, n INTEGER, sent INTEGER DEFAULT 0)");
        db.execSQL("CREATE INDEX pending ON batches(sent,id)");
        db.execSQL("CREATE INDEX session_order ON batches(s,id)");
        cacheTable(db);
    }
    private static void cacheTable(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE IF NOT EXISTS analysis_cache(s TEXT PRIMARY KEY, signature TEXT, result BLOB)");
    }
    @Override public void onUpgrade(SQLiteDatabase db,int oldVersion,int newVersion) { cacheTable(db); }
    synchronized String newSessionName(java.time.Instant instant) {
        String base=instant.atZone(java.time.ZoneId.systemDefault()).format(java.time.format.DateTimeFormatter.ofPattern("yyyy-MM-dd_HH-mm-ss_SSS_xx"));
        String name=base;int suffix=2;
        while(true){try(Cursor c=getReadableDatabase().rawQuery("SELECT 1 FROM sessions WHERE s=?",new String[]{name})){
            if(!c.moveToFirst())return name;
        }name=base+"_"+(suffix++);}
    }
    MotionAnalysis.Result analyze(String id) throws Exception {
        SQLiteDatabase db=getReadableDatabase();String signature;
        try(Cursor c=db.rawQuery("SELECT COUNT(*),COALESCE(MAX(id),0),COALESCE(SUM(n),0) FROM batches WHERE s=?",new String[]{id})){
            c.moveToFirst();signature=MotionAnalysis.VERSION+":"+c.getLong(0)+":"+c.getLong(1)+":"+c.getLong(2);
        }
        try(Cursor c=db.rawQuery("SELECT result FROM analysis_cache WHERE s=? AND signature=?",new String[]{id,signature})){
            if(c.moveToFirst())try{return MotionAnalysis.Result.decode(c.getBlob(0));}catch(IOException invalid){/* Rebuild derived data. */}
        }
        java.util.List<MotionAnalysis.Sample> motion=new java.util.ArrayList<>(),baro=new java.util.ArrayList<>();
        try(Cursor c=db.rawQuery("SELECT payload FROM batches WHERE s=? ORDER BY id",new String[]{id})){
            while(c.moveToNext()){
                if(Thread.currentThread().isInterrupted())throw new InterruptedException();
                JSONArray batch=new JSONArray(c.getString(0));
                for(int i=0;i<batch.length();i++){
                    JSONObject row=batch.getJSONObject(i),v=row.getJSONObject("values");long t=row.getLong("time");
                    if("motion".equals(row.getString("name"))){
                        double gx=v.getDouble("grav_x"),gy=v.getDouble("grav_y"),gz=v.getDouble("grav_z");
                        double norm=Math.sqrt(gx*gx+gy*gy+gz*gz);
                        double vertical=(v.getDouble("acc_x")*gx+v.getDouble("acc_y")*gy+v.getDouble("acc_z")*gz)/norm;
                        motion.add(new MotionAnalysis.Sample(t,vertical,0));
                    }else if("barometer".equals(row.getString("name"))){
                        double pressure=v.getDouble("pressure_hpa");
                        if(!Double.isFinite(pressure)||pressure<=0)throw new IOException("유효하지 않은 기압 값");
                        baro.add(new MotionAnalysis.Sample(t,v.getDouble("rel_alt_m"),pressure));
                    }
                    if(motion.size()+baro.size()>2000000)throw new IOException("측정이 너무 큽니다. 짧게 나누어 측정하세요");
                }
            }
        }
        MotionAnalysis.Result result=MotionAnalysis.analyze(motion,baro);
        if(Thread.currentThread().isInterrupted())throw new InterruptedException();
        byte[] bytes=result.encode();
        // Cache failure must not prevent viewing successfully computed results.
        try { db.execSQL("INSERT OR REPLACE INTO analysis_cache(s,signature,result) SELECT s,?,? FROM sessions WHERE s=?",new Object[]{signature,bytes,id}); }
        catch(SQLiteException ignored) {}
        return result;
    }

    void begin(String session,String device,JSONObject meta,String url) {
        getWritableDatabase().execSQL("INSERT INTO sessions VALUES(?,?,?,?)",new Object[]{session,device,meta.toString(),url});
    }
    void append(String s,JSONArray data) {
        getWritableDatabase().execSQL("INSERT INTO batches(s,payload,n) VALUES(?,?,?)",new Object[]{s,data.toString(),data.length()});
    }
    java.util.LinkedHashMap<String,String> list() throws Exception {
        java.util.LinkedHashMap<String,String> result = new java.util.LinkedHashMap<>();
        try (Cursor rows = getReadableDatabase().rawQuery(
                "SELECT t.s,t.meta,COALESCE(SUM(b.n),0),COALESCE(SUM(CASE WHEN b.sent=1 THEN b.n ELSE 0 END),0) FROM sessions t LEFT JOIN batches b ON t.s=b.s GROUP BY t.s ORDER BY t.rowid DESC",null)) {
            while (rows.moveToNext()) {
                JSONObject meta = new JSONObject(rows.getString(1));
                String date = meta.optString("startedAt","시각 없음");
                try {
                    date = java.time.Instant.parse(date).atZone(java.time.ZoneId.systemDefault())
                        .format(java.time.format.DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss"));
                } catch (java.time.DateTimeException ignored) {}
                result.put(rows.getString(0),date+" · "+rows.getLong(2)+"개 · 전송 "+rows.getLong(3)+"개"
                    +"\n"+rows.getString(0));
            }
        }
        return result;
    }
    synchronized void delete(java.util.List<String> selected) {
        SQLiteDatabase db = getWritableDatabase();
        db.beginTransaction();
        try {
            for (String id : selected) {
                db.delete("analysis_cache","s=?",new String[]{id});
                db.delete("batches","s=?",new String[]{id});
                db.delete("sessions","s=?",new String[]{id});
            }
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
    }
    synchronized void export(OutputStream output, java.util.List<String> selected) throws Exception {
        String[] motion = "acc_x acc_y acc_z grav_x grav_y grav_z gyro_x gyro_y gyro_z mag_x mag_y mag_z mag_accuracy quat_w quat_x quat_y quat_z".split(" ");
        SQLiteDatabase db = getReadableDatabase();
        try (ZipOutputStream zip = new ZipOutputStream(new BufferedOutputStream(output));
             Cursor sessions = db.rawQuery("SELECT s,meta,device FROM sessions ORDER BY rowid",null)) {
            while (sessions.moveToNext()) {
                String s = sessions.getString(0);
                if (!selected.contains(s)) continue;
                zip.putNextEntry(new ZipEntry(s+"/meta.json"));
                write(zip,new JSONObject(sessions.getString(1)).put("sessionId",s).put("deviceId",sessions.getString(2)).toString());
                zip.closeEntry();
                for (String name : new String[]{"motion","barometer"}) {
                    String[] keys = name.equals("motion") ? motion : new String[]{"pressure_hpa","rel_alt_m"};
                    boolean opened = false;
                    try (Cursor rows = db.rawQuery("SELECT payload FROM batches WHERE s=? ORDER BY id",new String[]{s})) {
                        while (rows.moveToNext()) {
                            JSONArray batch = new JSONArray(rows.getString(0));
                            StringBuilder lines = new StringBuilder();
                            for (int i=0;i<batch.length();i++) {
                                JSONObject item = batch.getJSONObject(i);
                                if (!name.equals(item.getString("name"))) continue;
                                if (!opened) {
                                    zip.putNextEntry(new ZipEntry(s+"/"+name+".csv"));
                                    lines.append("time,").append(String.join(",",keys)).append('\n');
                                    opened = true;
                                }
                                lines.append(item.getLong("time"));
                                JSONObject v = item.getJSONObject("values");
                                for (String key : keys) lines.append(',').append(v.isNull(key)?"":v.getString(key));
                                lines.append('\n');
                            }
                            write(zip,lines.toString());
                        }
                    }
                    if (opened) zip.closeEntry();
                }
            }
        }
    }
    private static void write(OutputStream out,String s) throws IOException { out.write(s.getBytes(StandardCharsets.UTF_8)); }
}
