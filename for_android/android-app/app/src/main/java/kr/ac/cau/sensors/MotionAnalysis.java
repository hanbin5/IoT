package kr.ac.cau.sensors;

import java.util.*;
import java.io.*;

/** Offline port of motion_floor_v2 (rules, not a trained model). No Android dependencies. */
final class MotionAnalysis {
    static final int VERSION=1;
    static final double FLOOR_HEIGHT=3.502521675813155;
    static final String[] LABELS={"정지","평지 걷기","계단 오르기","계단 내려가기","엘리베이터"};
    static class Sample {
        final long time; final double value, pressure;
        Sample(long t,double v,double p){time=t;value=v;pressure=p;}
    }
    static class Result {
        double[] time,height,pressure; int[] activity,floor;
        Result(int n){time=new double[n];height=new double[n];pressure=new double[n];activity=new int[n];floor=new int[n];}
        byte[] encode() throws IOException {
            ByteArrayOutputStream bytes=new ByteArrayOutputStream();
            try(DataOutputStream o=new DataOutputStream(bytes)){
                o.writeInt(VERSION);o.writeInt(time.length);
                for(int i=0;i<time.length;i++){o.writeDouble(time[i]);o.writeDouble(height[i]);o.writeDouble(pressure[i]);o.writeInt(activity[i]);o.writeInt(floor[i]);}
            } return bytes.toByteArray();
        }
        static Result decode(byte[] bytes) throws IOException {
            try(DataInputStream in=new DataInputStream(new ByteArrayInputStream(bytes))){
                if(in.readInt()!=VERSION)throw new IOException("분석 버전 변경");
                int n=in.readInt();if(n<20 || n>1000000 || bytes.length!=8+32L*n)throw new IOException("캐시 형식 오류");
                Result r=new Result(n);for(int i=0;i<n;i++){r.time[i]=in.readDouble();r.height[i]=in.readDouble();r.pressure[i]=in.readDouble();r.activity[i]=in.readInt();r.floor[i]=in.readInt();
                    if(!Double.isFinite(r.time[i])||!Double.isFinite(r.height[i])||!Double.isFinite(r.pressure[i])||r.activity[i]<0||r.activity[i]>4||Math.abs(r.floor[i])>50||(i>0&&r.time[i]<=r.time[i-1]))throw new IOException("캐시 값 오류");
                }return r;
            }
        }
    }
    private static final double[][] SOS={{0.049532996357253174,0.09906599271450635,0.049532996357253174,1.0,-0.8016302031785858,0.44959933277646735},{1.0,0.0,-1.0,1.0,-1.2799166268639646,0.32491969623290645},{1.0,-2.0,1.0,1.0,-1.9390043038360352,0.9430300670802169}};
    private static final double[][] ZI={{0.25624080732992244,-0.0879427017610235},{-0.3057738036871753,-0.30577380368717566},{-0.0,0.0}};
    private static void cancelled() throws InterruptedException {if(Thread.currentThread().isInterrupted())throw new InterruptedException();}
    private static List<Sample> clean(List<Sample> input,double maxGap) throws Exception {
        input.sort(Comparator.comparingLong(x->x.time));
        ArrayList<Sample> out=new ArrayList<>();
        for(Sample x:input){
            if(!Double.isFinite(x.value))throw new IOException("유효하지 않은 센서 값이 있습니다");
            if(!out.isEmpty()){
                long dt=x.time-out.get(out.size()-1).time;
                if(dt==0){out.set(out.size()-1,x);continue;}
                if(dt/1e9>maxGap)throw new IOException("센서 데이터가 오래 끊긴 기록입니다. 연속된 측정을 사용하세요");
            }out.add(x);
        }return out;
    }
    static Result analyze(List<Sample> motion,List<Sample> baro) throws Exception {
        cancelled();motion=clean(motion,.5);baro=clean(baro,1);
        if(motion.size()<100 || baro.size()<20)throw new IOException("IMU와 기압 데이터가 부족합니다");
        long origin=motion.get(0).time;
        double start=Math.max(0,(baro.get(0).time-origin)/1e9);
        double end=(Math.min(motion.get(motion.size()-1).time,baro.get(baro.size()-1).time)-origin)/1e9;
        if(end-start<10)throw new IOException("두 센서가 함께 기록된 구간이 10초 이상 필요합니다");
        if(end-start>14400)throw new IOException("한 번에 분석 가능한 길이는 4시간입니다. 짧게 나누어 측정하세요");
        int n=(int)Math.ceil((end-start)/.5),ng=(int)Math.ceil((end-start)/.02);
        Result r=new Result(n);double[] h=interpolate(baro,origin,start,.5,n,false);
        double[] p=interpolate(baro,origin,start,.5,n,true);
        double[] energySignal=interpolate(motion,origin,start,.02,ng,false);energySignal=filter(energySignal);
        double[] smoothed=new double[n];for(int i=0;i<n;i++){double[] w=new double[5];for(int k=-2;k<=2;k++)w[k+2]=h[Math.max(0,Math.min(n-1,i+k))];smoothed[i]=median(w);}
        h=smoothed;double[] slope=new double[n];
        for(int i=0;i<n;i++){
            if(i%256==0)cancelled();r.time[i]=start+i*.5;
            int a=Math.max(0,(int)Math.ceil((i*.5-1.5)/.02-1e-8)),b=Math.min(ng-1,(int)Math.floor((i*.5+1.5)/.02+1e-8));
            double mean=0,ss=0;for(int k=a;k<=b;k++)mean+=energySignal[k];mean/=b-a+1;
            for(int k=a;k<=b;k++)ss+=Math.pow(energySignal[k]-mean,2);double e=Math.sqrt(ss/(b-a+1));
            a=Math.max(0,i-6);b=Math.min(n-1,i+6);double[] pairs=new double[(b-a+1)*(b-a)/2];int at=0;
            for(int k=a;k<=b;k++)for(int l=k+1;l<=b;l++)pairs[at++]=(h[l]-h[k])/((l-k)*.5);
            slope[i]=median(pairs);int y=e<.6?0:1;
            if(e>=.6 && slope[i]>.10)y=2;if(e>=.6 && slope[i]<-.10)y=3;if(e<.6 && Math.abs(slope[i])>.15)y=4;
            r.activity[i]=y;r.height[i]=h[i]-h[0];r.pressure[i]=p[i]-p[0];
        }
        smooth(r.activity);
        double bias=median(Arrays.copyOf(h,Math.min(10,n))),levelTime=0;int floor=0,candidate=Integer.MIN_VALUE,held=0;
        for(int i=0;i<n;i++){
            boolean vertical=r.activity[i]>=2 || Math.abs(slope[i])>.08;
            levelTime=vertical?0:levelTime+.5;
            if(levelTime>=10)bias+=Math.max(-.005,Math.min(.005,h[i]-floor*FLOOR_HEIGHT-bias));
            double corrected=h[i]-bias;int nearest=Math.max(-50,Math.min(50,(int)Math.ceil(corrected/FLOOR_HEIGHT-.5)));
            if(nearest!=floor && Math.abs(corrected-nearest*FLOOR_HEIGHT)<.75){
                if(candidate==nearest)held++;else{candidate=nearest;held=1;}
                if(held>=4){floor=nearest;candidate=Integer.MIN_VALUE;held=0;}
            }else{candidate=Integer.MIN_VALUE;held=0;}r.floor[i]=floor;
        }return r;
    }
    private static double[] interpolate(List<Sample> s,long origin,double start,double step,int n,boolean pressure) throws InterruptedException {
        double[] out=new double[n];int k=0;
        for(int i=0;i<n;i++){
            if(i%4096==0)cancelled();double t=start+i*step;
            while(k+1<s.size() && (s.get(k+1).time-origin)/1e9<t)k++;
            Sample a=s.get(k),b=s.get(Math.min(k+1,s.size()-1));double av=pressure?a.pressure:a.value,bv=pressure?b.pressure:b.value;
            out[i]=a.time==b.time?av:av+(bv-av)*Math.max(0,Math.min(1,(t-(a.time-origin)/1e9)/((b.time-a.time)/1e9)));
        }return out;
    }
    private static double median(double[] a){Arrays.sort(a);int n=a.length;return n%2==1?a[n/2]:(a[n/2-1]+a[n/2])/2;}
    private static double[] pass(double[] input){
        double[] out=input.clone();double first=input[0];
        for(int s=0;s<SOS.length;s++){
            double[] c=SOS[s];double z1=ZI[s][0]*first,z2=ZI[s][1]*first;
            for(int i=0;i<out.length;i++){double x=out[i],y=c[0]*x+z1;z1=c[1]*x-c[4]*y+z2;z2=c[2]*x-c[5]*y;out[i]=y;}
        }return out;
    }
    private static void reverse(double[] a){for(int i=0,j=a.length-1;i<j;i++,j--){double x=a[i];a[i]=a[j];a[j]=x;}}
    private static double[] filter(double[] x){
        int pad=21;double[] a=new double[x.length+2*pad];System.arraycopy(x,0,a,pad,x.length);
        for(int i=0;i<pad;i++){a[i]=2*x[0]-x[pad-i];a[pad+x.length+i]=2*x[x.length-1]-x[x.length-2-i];}
        a=pass(a);reverse(a);a=pass(a);reverse(a);return Arrays.copyOfRange(a,pad,pad+x.length);
    }
    static void smooth(int[] y){
        int[] original=y.clone();for(int i=0;i<y.length;i++){int[] c=new int[5];for(int k=Math.max(0,i-1);k<=Math.min(y.length-1,i+1);k++)c[original[k]]++;int best=0;for(int k=1;k<5;k++)if(c[k]>c[best])best=k;y[i]=best;}
        for(int l=0;l<y.length;){int r=l+1;while(r<y.length && y[r]==y[l])r++;if(y[l]>=2 && (r-l)*.5<3)Arrays.fill(y,l,r,y[l]==4?0:1);l=r;}
        for(int l=0;l<y.length;){int r=l+1;while(r<y.length && y[r]==y[l])r++;if(l>0 && r<y.length && (r-l)*.5<=6 && y[l]<2 && y[l-1]==y[r] && (y[r]==2 || y[r]==3))Arrays.fill(y,l,r,y[r]);l=r;}
    }
}
