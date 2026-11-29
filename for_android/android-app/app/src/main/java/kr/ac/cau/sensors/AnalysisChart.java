package kr.ac.cau.sensors;

import android.content.Context;
import android.graphics.*;
import android.view.View;
import java.util.Locale;

/** Four synchronized time axes; no bitmap storage or chart-library dependency. */
final class AnalysisChart extends View {
    private final MotionAnalysis.Result r;private final int kind;
    private final Paint paint=new Paint(Paint.ANTI_ALIAS_FLAG);private final Path path=new Path();
    private int selected,zoom=1;
    AnalysisChart(Context c,MotionAnalysis.Result result,int k){super(c);r=result;kind=k;setBackgroundColor(Color.WHITE);}
    void select(int index,int factor){selected=index;zoom=factor;invalidate();}
    private float dp(float n){return n*getResources().getDisplayMetrics().density;}
    private double value(int i){return kind==0?r.activity[i]:kind==1?r.height[i]:kind==2?r.floor[i]:r.pressure[i];}
    @Override protected void onDraw(Canvas c){super.onDraw(c);
        int count=r.time.length,span=Math.max(20,(int)Math.ceil(count/(double)zoom));span=Math.min(count,span);
        int first=Math.max(0,Math.min(count-span,selected-span/2)),last=first+span-1;
        float left=dp(kind==0?85:66),right=getWidth()-dp(12),top=dp(15),bottom=getHeight()-dp(40);
        if(right<=left||bottom<=top)return;
        double min=0,max=0;
        for(int i=first;i<=last;i++){min=Math.min(min,value(i));max=Math.max(max,value(i));}
        if(kind==0){min=-.35;max=4.35;}else{double pad=Math.max(kind==3?.02:.3,(max-min)*.1);min-=pad;max+=pad;}
        paint.setTextSize(dp(11));paint.setStrokeWidth(dp(1));paint.setStyle(Paint.Style.FILL);
        int ticks=kind==0?4:4;
        for(int k=0;k<=ticks;k++){
            double v=kind==0?k:min+(max-min)*k/ticks;float y=(float)(bottom-(v-min)/(max-min)*(bottom-top));
            paint.setColor(0xffe1e7ec);c.drawLine(left,y,right,y,paint);paint.setColor(0xff435366);paint.setTextAlign(Paint.Align.RIGHT);
            c.drawText(kind==0?MotionAnalysis.LABELS[k]:String.format(Locale.KOREA,kind==3?"%.2f":"%.1f",v),left-dp(6),y+dp(4),paint);
        }
        for(int k=0;k<=4;k++){
            float x=left+(right-left)*k/4;paint.setColor(0xffe1e7ec);c.drawLine(x,top,x,bottom,paint);
            paint.setColor(0xff435366);paint.setTextAlign(k==0?Paint.Align.LEFT:k==4?Paint.Align.RIGHT:Paint.Align.CENTER);
            c.drawText(String.format(Locale.KOREA,"%.0f",r.time[first]+(r.time[last]-r.time[first])*k/4),x,bottom+dp(17),paint);
        }
        paint.setTextAlign(Paint.Align.CENTER);c.drawText("경과 시간 (초)",(left+right)/2,getHeight()-dp(3),paint);
        c.save();c.clipRect(left,top,right,bottom);path.reset();float previousY=0;
        for(int i=first;i<=last;i++){
            float x=left+(right-left)*(i-first)/Math.max(1,last-first);float y=(float)(bottom-(value(i)-min)/(max-min)*(bottom-top));
            if(i==first)path.moveTo(x,y);else{if(kind==0||kind==2)path.lineTo(x,previousY);path.lineTo(x,y);}previousY=y;
        }
        paint.setColor(kind==0?0xff6d43ac:kind==3?0xff00806c:0xff2168be);paint.setStyle(Paint.Style.STROKE);paint.setStrokeWidth(dp(1.6f));c.drawPath(path,paint);
        float cursor=left+(right-left)*(selected-first)/Math.max(1,last-first);paint.setColor(0xffdc6931);paint.setStrokeWidth(dp(1));c.drawLine(cursor,top,cursor,bottom,paint);c.restore();paint.setStyle(Paint.Style.FILL);
        setContentDescription("선택 시각 "+r.time[selected]+"초, 값 "+(kind==0?MotionAnalysis.LABELS[r.activity[selected]]:value(selected)));
    }
}
