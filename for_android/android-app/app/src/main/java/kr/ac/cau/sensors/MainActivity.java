package kr.ac.cau.sensors;

import android.app.Activity;
import android.content.Intent;
import android.os.*;
import android.text.InputType;
import android.view.*;
import android.widget.*;
import java.net.URI;

public class MainActivity extends Activity {
    private final Handler handler = new Handler(Looper.getMainLooper());
    private EditText address;
    private Button action, export;
    private CheckBox upload;
    private boolean exporting;
    private java.util.ArrayList<String> exportIds = new java.util.ArrayList<>();
    private TextView status;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        if (state != null && state.getStringArrayList("exportIds") != null) exportIds = state.getStringArrayList("exportIds");
        ScrollView scroll = new ScrollView(this);
        scroll.setFitsSystemWindows(true);
        LinearLayout form = new LinearLayout(this);
        form.setOrientation(LinearLayout.VERTICAL);
        int pad = Math.round(20*getResources().getDisplayMetrics().density);
        form.setPadding(pad,pad,pad,pad);
        scroll.addView(form);
        setContentView(scroll);
        TextView title = new TextView(this);
        title.setText("실시간 센서 수집");
        title.setTextSize(28);
        form.addView(title);
        upload = new CheckBox(this);
        upload.setText("노트북에 실시간 전송 (휴대폰에도 저장)");
        upload.setChecked(getSharedPreferences("settings",0).getBoolean("upload",false));
        form.addView(upload);
        TextView label = new TextView(this);
        label.setText("노트북 주소: http://IPv4:8000/app");
        form.addView(label);
        address = new EditText(this);
        address.setId(View.generateViewId());
        label.setLabelFor(address.getId());
        address.setSingleLine();
        address.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        address.setText(getSharedPreferences("settings",0).getString("url",""));
        form.addView(address);
        action = new Button(this);
        form.addView(action);
        export = new Button(this);
        export.setText("저장한 측정 관리");
        form.addView(export);
        export.setOnClickListener(v -> showRecordings());
        status = new TextView(this);
        status.setTextSize(17);
        status.setTextIsSelectable(true);
        form.addView(status);
        TextView help = new TextView(this);
        help.setPadding(0,pad,0,0);
        help.setText("노트북 live-monitor/server.py 실행 → 전송 체크 → 노트북 주소 입력. 1층에서 수집 시작 후 3초 이상 정지한 다음 이동하세요. 화면을 꺼도 수집하며 결과는 노트북 브라우저에서 확인합니다. 앱 버전 1.2");
        form.addView(help);
        action.setOnClickListener(v -> {
            Intent intent = new Intent(this,Recorder.class);
            if ("recording".equals(Recorder.phase)) startService(intent.setAction("stop"));
            else if ("idle".equals(Recorder.phase)) {
                String url = address.getText().toString().trim();
                if (upload.isChecked()) try {
                    URI uri = new URI(url);
                    if (uri.getHost()==null || !("http".equals(uri.getScheme()) || "https".equals(uri.getScheme())))
                        throw new IllegalArgumentException();
                } catch (Exception ex) { address.setError("http 또는 https 서버 주소를 입력하세요"); return; }
                getSharedPreferences("settings",0).edit().putString("url",url).putBoolean("upload",upload.isChecked()).apply();
                startForegroundService(intent.putExtra("url",upload.isChecked()?url:null));
            }
            action.setEnabled(false);
        });
    }

    private final Runnable refresh = new Runnable() {
        @Override public void run() {
            String phase = Recorder.phase;
            address.setEnabled("idle".equals(phase) && upload.isChecked());
            upload.setEnabled("idle".equals(phase));
            export.setEnabled("idle".equals(phase) && !exporting);
            action.setEnabled(!"draining".equals(phase) && !exporting);
            action.setText("idle".equals(phase)?"수집 시작":"recording".equals(phase)?"중지":"저장 중…");
            status.setText(Recorder.report + (upload.isChecked() ? "\n"+getSharedPreferences("settings",0).getString("uploadState","서버 전송 대기") : ""));
            handler.postDelayed(this,400);
        }
    };
    private void showRecordings() {
        exporting = true;
        new Thread(() -> {
            try {
                java.util.LinkedHashMap<String,String> items = Recordings.open(this).list();
                runOnUiThread(() -> {
                    if (isFinishing() || isDestroyed()) return;
                    exporting = false;
                    if (items.isEmpty()) {
                        Toast.makeText(this,"저장한 측정이 없습니다",Toast.LENGTH_SHORT).show();
                        return;
                    }
                    String[] ids = items.keySet().toArray(new String[0]);
                    String[] labels = items.values().toArray(new String[0]);
                    boolean[] checked = new boolean[ids.length];
                    Button analyze = new Button(this);
                    analyze.setText("선택한 측정 분석 (1개)");
                    LinearLayout panel=new LinearLayout(this);
                    panel.setOrientation(LinearLayout.VERTICAL);
                    panel.addView(analyze);
                    ListView list=new ListView(this);
                    list.setChoiceMode(ListView.CHOICE_MODE_MULTIPLE);
                    list.setAdapter(new ArrayAdapter<>(this,android.R.layout.simple_list_item_multiple_choice,labels));
                    list.setOnItemClickListener((parent,view,position,itemId)->checked[position]=list.isItemChecked(position));
                    int height=Math.min(Math.round(320*getResources().getDisplayMetrics().density),
                        Math.round(getResources().getDisplayMetrics().heightPixels*.35f));
                    panel.addView(list,new LinearLayout.LayoutParams(-1,height));
                    android.app.AlertDialog dialog = new android.app.AlertDialog.Builder(this)
                        .setTitle("측정 선택 ("+ids.length+"개)")
                        .setView(panel)
                        .setPositiveButton("내보내기",null)
                        .setNeutralButton("삭제",null)
                        .setNegativeButton("닫기",null).create();
                    analyze.setOnClickListener(v -> {
                        java.util.ArrayList<String> selected = selection(ids,checked);
                        if (selected.size()!=1) {
                            if(selected.size()>1)Toast.makeText(this,"분석할 측정 하나만 선택하세요",Toast.LENGTH_SHORT).show();
                            return;
                        }
                        String id=selected.get(0);
                        dialog.dismiss();
                        startActivity(new Intent(this,AnalysisActivity.class).putExtra("session",id).putExtra("label",items.get(id)));
                    });
                    dialog.setOnShowListener(d -> {
                        dialog.getButton(-1).setOnClickListener(v -> {
                            java.util.ArrayList<String> selected = selection(ids,checked);
                            if (selected.isEmpty()) return;
                            exportIds = selected;
                            dialog.dismiss();
                            startActivityForResult(new Intent(Intent.ACTION_CREATE_DOCUMENT)
                                .addCategory(Intent.CATEGORY_OPENABLE).setType("application/zip")
                                .putExtra(Intent.EXTRA_TITLE,exportIds.size()==1 ? exportIds.get(0)+".zip" : "sensor-recordings_"+java.time.LocalDateTime.now().format(java.time.format.DateTimeFormatter.ofPattern("yyyy-MM-dd_HH-mm-ss"))+".zip"),1);
                        });
                        dialog.getButton(-3).setOnClickListener(v -> {
                            java.util.ArrayList<String> selected = selection(ids,checked);
                            if (selected.isEmpty()) return;
                            new android.app.AlertDialog.Builder(this)
                                .setTitle(selected.size()+"개 측정 삭제")
                                .setMessage("선택한 휴대전화 원본을 삭제합니다. 복구할 수 없습니다. 미전송 데이터도 삭제되며 이미 서버에 저장한 데이터는 서버에 남습니다.")
                                .setNegativeButton("취소",null)
                                .setPositiveButton("삭제",(confirm,which) -> {
                                    dialog.dismiss();
                                    deleteRecordings(selected);
                                }).show();
                        });
                    });
                    dialog.show();
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    exporting = false;
                    Toast.makeText(this,"목록 조회 실패 · "+e.getMessage(),Toast.LENGTH_LONG).show();
                });
            }
        }).start();
    }
    private java.util.ArrayList<String> selection(String[] ids,boolean[] checked) {
        java.util.ArrayList<String> result = new java.util.ArrayList<>();
        for (int i=0;i<ids.length;i++) if (checked[i]) result.add(ids[i]);
        if (result.isEmpty()) Toast.makeText(this,"측정을 선택하세요",Toast.LENGTH_SHORT).show();
        return result;
    }
    private void deleteRecordings(java.util.ArrayList<String> selected) {
        exporting = true;
        new Thread(() -> {
            String message;
            try {
                for (String id : selected) {
                    androidx.work.WorkManager.getInstance(this).cancelUniqueWork("upload-"+id).getResult().get();
                }
                Recordings.open(this).delete(selected);
                message = selected.size()+"개 측정 삭제 완료";
            } catch (Exception e) { message = "삭제 실패 · "+e.getMessage(); }
            final String text = message;
            runOnUiThread(() -> {
                exporting = false;
                Toast.makeText(this,text,Toast.LENGTH_LONG).show();
                showRecordings();
            });
        }).start();
    }
    @Override protected void onSaveInstanceState(Bundle out) {
        out.putStringArrayList("exportIds",exportIds);
        super.onSaveInstanceState(out);
    }
    @Override protected void onActivityResult(int code,int result,Intent data) {
        super.onActivityResult(code,result,data);
        if (code!=1 || result!=RESULT_OK || data==null || data.getData()==null) return;
        exporting = true;
        new Thread(() -> {
            String message;
            try (java.io.OutputStream out = getContentResolver().openOutputStream(data.getData(),"wt")) {
                if (out==null) throw new java.io.IOException("파일을 열 수 없습니다");
                Recordings.open(this).export(out, exportIds);
                message = "CSV ZIP 저장 완료";
            } catch (Exception e) { message = "내보내기 실패 · "+e.getMessage(); }
            final String resultText = message;
            runOnUiThread(() -> { exporting = false; Toast.makeText(this,resultText,Toast.LENGTH_LONG).show(); });
        }).start();
    }
    @Override protected void onStart() { super.onStart(); refresh.run(); }
    @Override protected void onStop() { handler.removeCallbacks(refresh); super.onStop(); }
}
