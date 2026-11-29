package kr.ac.cau.sensors;

import android.app.Activity;
import android.os.Bundle;
import android.widget.*;
import java.util.Locale;
import java.util.concurrent.*;

/** On-device, offline analysis of one completed SQLite recording. */
public class AnalysisActivity extends Activity {
    private final ExecutorService worker=Executors.newSingleThreadExecutor();
    private Future<?> task;
    private LinearLayout content;
    private TextView detail;
    private MotionAnalysis.Result result;
    private final java.util.List<AnalysisChart> charts=new java.util.ArrayList<>();
    private int selected,zoom=1;
    @Override public void onCreate(Bundle state){
        super.onCreate(state);
        if(state!=null){selected=state.getInt("selected");zoom=state.getInt("zoom",1);}
        ScrollView scroll=new ScrollView(this);scroll.setFitsSystemWindows(true);
        content=new LinearLayout(this);content.setOrientation(LinearLayout.VERTICAL);
        int p=dp(16);content.setPadding(p,p,p,p);scroll.addView(content);setContentView(scroll);
        Button back=new Button(this);back.setText("돌아가기");back.setOnClickListener(v->finish());content.addView(back);
        TextView title=new TextView(this);title.setText("측정 분석");title.setTextSize(26);content.addView(title);
        TextView name=new TextView(this);String label=getIntent().getStringExtra("label");name.setText(label==null?"":label);content.addView(name);
        detail=new TextView(this);detail.setText("센서 데이터를 분석하고 있습니다…\n처음 열 때 계산하며, 이후에는 저장된 분석 결과를 사용합니다.");detail.setTextSize(16);content.addView(detail);
        String id=getIntent().getStringExtra("session");
        task=worker.submit(()->{
            long start=android.os.SystemClock.elapsedRealtime();
            try{
                if(id==null)throw new IllegalArgumentException("측정이 선택되지 않았습니다");
                MotionAnalysis.Result r=Recordings.open(getApplicationContext()).analyze(id);
                long ms=android.os.SystemClock.elapsedRealtime()-start;
                runOnUiThread(()->{if(!isDestroyed()&&!isFinishing()){result=r;show(ms);}});
            }catch(InterruptedException cancelled){Thread.currentThread().interrupt();}
            catch(Exception e){runOnUiThread(()->{if(!isDestroyed()&&!isFinishing())detail.setText("분석할 수 없습니다\n"+e.getMessage()+"\n원본 측정은 그대로 보관됩니다.");});}
        });
    }
    private int dp(int n){return Math.round(n*getResources().getDisplayMetrics().density);}
    private void show(long ms){
        selected=Math.max(0,Math.min(selected,result.time.length-1));
        TextView info=new TextView(this);info.setText(String.format(Locale.KOREA,
            "준비 %.2f초 · 출력 간격 0.5초\n시작점 = 상대높이 0 m / 상대 층 0 / 기압변화 0 hPa\n상대 층은 시작 층으로부터의 이동량입니다. 층간 높이 %.3f m 기준의 추정값이며, 계단참의 짧은 이동은 계단에 포함합니다.",ms/1000.0,MotionAnalysis.FLOOR_HEIGHT));content.addView(info);
        LinearLayout controls=new LinearLayout(this);
        for(int factor:new int[]{1,2,4,8}){Button b=new Button(this);b.setText(factor==1?"전체":factor+"배");b.setOnClickListener(v->{zoom=factor;update();});controls.addView(b,new LinearLayout.LayoutParams(0,-2,1));}content.addView(controls);
        SeekBar seek=new SeekBar(this);seek.setMax(result.time.length-1);seek.setProgress(selected);seek.setContentDescription("그래프 시각 선택");content.addView(seek);
        seek.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener(){
            public void onProgressChanged(SeekBar b,int p,boolean user){selected=p;update();}
            public void onStartTrackingTouch(SeekBar b){}public void onStopTrackingTouch(SeekBar b){}
        });
        String[] titles={"행동 추정","상대높이 (m)","상대 층 (층)","기압변화 (hPa)"};
        for(int k=0;k<4;k++){
            TextView heading=new TextView(this);heading.setText(titles[k]);heading.setTextSize(19);heading.setPadding(0,dp(16),0,0);content.addView(heading);
            AnalysisChart chart=new AnalysisChart(this,result,k);charts.add(chart);content.addView(chart,new LinearLayout.LayoutParams(-1,dp(235)));
        }update();
    }
    private void update(){if(result==null)return;
        detail.setText(String.format(Locale.KOREA,"%.1f초 · %s\n높이 %+.2f m · 상대 층 %+d · 기압 %+.3f hPa",result.time[selected],MotionAnalysis.LABELS[result.activity[selected]],result.height[selected],result.floor[selected],result.pressure[selected]));
        for(AnalysisChart chart:charts)chart.select(selected,zoom);
    }
    @Override protected void onSaveInstanceState(Bundle out){out.putInt("selected",selected);out.putInt("zoom",zoom);super.onSaveInstanceState(out);}
    @Override protected void onDestroy(){if(task!=null)task.cancel(true);worker.shutdownNow();super.onDestroy();}
}
