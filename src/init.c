// SPDX-License-Identifier: GPL-2.0-only
#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64
#define _TIME_BITS 64
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <limits.h>
#include <stdint.h>
#include <string.h>
#include <stdbool.h>
#include <time.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#include <poll.h>
#include <termios.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/timerfd.h>
#include <linux/input.h>

#define BAT "/sys/class/power_supply/BATTERY/"
#define RTC "/sys/class/rtc/rtc0/"
#define PM "/sys/power/"
#define CPU "/sys/devices/system/cpu/"
#define DT "/sys/firmware/devicetree/base/"
#define SUCCESS PM "suspend_stats/success"
#define UNKNOWN (-1LL)
#define MAXINPUT 24
static struct pollfd keys[MAXINPUT];
static int nkeys;
static char message[112]="Select 1 for the first 20 second wake test.";
static char rows[4][112];
static bool passed[2];
static const char *mode[] = {"freeze", "standby"};
static const char *label[] = {"s2idle", "standby"};
struct reading { long long sec, charge, count, bat, ac, usb, boot, mono; };

static int readstr(const char *p, char *dst, size_t cap) {
    int fd=open(p,O_RDONLY|O_CLOEXEC);
    dst[0]=0;
    if(fd<0) return -1;
    ssize_t n=read(fd,dst,cap-1);
    close(fd);
    if(n<0) return -1;
    dst[n]=0;
    dst[strcspn(dst,"\r\n")]=0;
    return (int)n;
}
static long long number(const char *p) {
    char s[64],*end;
    if(readstr(p,s,sizeof s)<=0) return UNKNOWN;
    errno=0;
    long long n=strtoll(s,&end,10);
    return (errno || end==s || *end || n<0) ? UNKNOWN : n;
}
static long long msec(clockid_t id) {
    struct timespec t;
    if(clock_gettime(id,&t)) return UNKNOWN;
    return (long long)t.tv_sec*1000+t.tv_nsec/1000000;
}
static struct reading sample(void) {
    struct reading x;
    x.ac=number("/sys/class/power_supply/AC/online");
    x.usb=number("/sys/class/power_supply/USB/online");
    x.bat=number(BAT "capacity");
    x.count=number(SUCCESS);
    x.charge=number(BAT "charge_now");
    x.sec=number(RTC "since_epoch");
    x.boot=msec(CLOCK_BOOTTIME);
    x.mono=msec(CLOCK_MONOTONIC);
    return x;
}
static bool unplugged(struct reading x) {
    return x.ac==0 && x.usb==0;
}
static bool timed_ok(struct reading a,struct reading b,int seconds,int err) {
    long long d=b.sec-a.sec;
    return !err && a.sec>0 && a.count>=0 && b.count==a.count+1
        && d>=seconds-3 && d<=seconds+5;
}
static bool comparable(struct reading a,struct reading b,int seconds,int err) {
    return seconds>=900 && timed_ok(a,b,seconds,err) && unplugged(a) && unplugged(b)
        && a.charge>=b.charge && b.charge>0 && a.charge<=5000000 && a.charge-b.charge<=500000;
}
static long long mean10(struct reading a,struct reading b) {
    long long d=b.sec-a.sec;
    return ((a.charge-b.charge)*36+d/2)/d;
}
static int selftest(void) {
    struct reading a={.sec=100000,.count=10,.charge=1786000}, b=a;
    b.sec+=900; b.count++; b.charge-=39000;
    if(!comparable(a,b,900,0)||mean10(a,b)!=1560) return 1;
    b.usb=1; if(comparable(a,b,900,0)) return 2;
    b.usb=-1; if(comparable(a,b,900,0)) return 3;
    b.usb=0; b.sec=a.sec+20;
    if(comparable(a,b,20,0)||!timed_ok(a,b,20,0)||timed_ok(a,b,900,0)) return 4;
    if(timed_ok(a,b,20,EIO)) return 5;
    b.count=a.count; if(timed_ok(a,b,20,0)) return 6;
    b.count++; b.sec=a.sec+900; b.charge=UNKNOWN;
    if(comparable(a,b,900,0)) return 7;
    b.charge=a.charge+1000; if(comparable(a,b,900,0)) return 8;
    a.count=UNKNOWN; if(timed_ok(a,b,900,0)) return 9;
    return 0;
}
static void console(const char *path) {
    int fd=open(path,O_RDWR|O_NOCTTY);
    if(fd<0) return;
    for(int i=0;i<3;i++) dup2(fd,i);
    if(fd>2) close(fd);
    struct termios t;
    if(tcgetattr(0,&t)==0) {
        t.c_lflag&=~(ECHO|ICANON|ISIG);
        t.c_oflag|=OPOST|ONLCR;
        tcsetattr(0,TCSANOW,&t);
    }
}
static void finish(void) {
    puts("\nRestarting. Leave the keyboard alone for the regular SD boot.");
    sleep(2);
    reboot(RB_AUTOBOOT);
    for(;;) pause();
}
static void devices(void) {
    char p[80];
    for(int i=0;i<nkeys;i++) close(keys[i].fd);
    nkeys=0;
    for(int i=0;i<MAXINPUT;i++) {
        snprintf(p,sizeof p,"/dev/input/event%d",i);
        int fd=open(p,O_RDONLY|O_NONBLOCK|O_CLOEXEC);
        if(fd>=0) keys[nkeys++]=(struct pollfd){.fd=fd,.events=POLLIN};
    }
}
static int nextkey(int timeout) {
    if(poll(keys,nkeys,timeout)<=0) return 0;
    struct input_event e;
    for(int i=0;i<nkeys;i++){
        if(keys[i].revents&(POLLERR|POLLHUP|POLLNVAL)) {devices();return 0;}
        if(!(keys[i].revents&POLLIN))continue;
        while(read(keys[i].fd,&e,sizeof e)==sizeof e) {
            if(e.type==EV_KEY && e.value==1) return e.code;
        }
    }
    return 0;
}
static void show(void) {
    struct reading x=sample();
    char states[100],cpus[60],driver[60],mem[80];
    readstr(PM "state",states,sizeof states);
    readstr(PM "mem_sleep",mem,sizeof mem);
    readstr(CPU "online",cpus,sizeof cpus);
    readstr(CPU "cpuidle/current_driver",driver,sizeof driver);
    printf("\033[0m\033[2J\033[H\033[1;36m DM200  /  SLEEP TEST 01  /  RAM ONLY\033[0m\n\n");
    printf(" Battery %lld%%    Charge %lld uAh    AC %lld    USB %lld    RTC %lld\n",x.bat,x.charge,x.ac,x.usb,x.sec);
    printf(" CPUs %s    Idle %s    State %s    mem_sleep %s\n\n",cpus,driver[0]?driver:"n/a",states,mem);
    puts(" Keep lid OPEN. Unplug USB. Do not press keys while measuring.\n"
         " A timer requests wake-up. If late, tap the power button once.\n\n"
         "   1    s2idle    20 s     First check\n"
         "   2    standby   20 s     Try after 1 passes\n"
         "   3    s2idle    15 min   Compare after both short checks\n"
         "   4    standby   15 min   Compare after both short checks\n\n"
         "   R    Restart normally      Space    Refresh");
    printf("\n Short checks    s2idle: %s    standby: %s\n\n",passed[0]?"PASS":"--",passed[1]?"PASS":"--");
    for(int i=0;i<4;i++) printf(" %d  %-7s %s\n",i+1,label[i%2],rows[i]);
    printf("\n\033[1;33m %s\033[0m\n\n",message);
    puts(" Photograph results before R. No results are saved or sent.\n"
         " -1 = unavailable. A short check does not measure battery life.\n"
         " standby = single CPU waiting for an interrupt. No DDR power changes.");
}
static int trigger(int which) {
    int fd=open(PM "state",O_WRONLY|O_CLOEXEC);
    if(fd<0) return errno;
    size_t n=strlen(mode[which]);
    ssize_t ret=write(fd,mode[which],n);
    int error=ret<0?errno:((size_t)ret==n?0:EIO);
    close(fd);
    return error;
}
static void run(int slot) {
    int w=slot%2,seconds=slot<2?20:900;
    char states[80],initial[64],restored[64];
    if((w&&!passed[0]) || (slot>=2&&(!passed[0]||!passed[1]))) {
        strcpy(message,"Check 1, then 2, before the 15-minute tests."); return;
    }
    if(readstr(PM "state",states,sizeof states)<0 || !strstr(states,mode[w])) {
        strcpy(message,"Power state unavailable. Take a photo and press R.");return;
    }
    if(readstr(CPU "online",initial,sizeof initial)<1 || strcmp(initial,"0-3")){
        strcpy(message,"All four CPU cores must be online. Press Space to refresh.");return;
    }
    struct reading first=sample();
    if(!unplugged(first) || first.bat<20 || first.bat>100 || first.charge<=0) {
        strcpy(message,"Need battery >=20%, charge reading, AC=0 and USB=0. Unplug USB and refresh.");return;
    }
    if(first.sec<=0 || first.count<0 || number(RTC "wakealarm")>0) {
        strcpy(message,"RTC or suspend statistics unavailable, or an RTC alarm already exists. Test blocked.");return;
    }
    printf("\n Starting %s for %d seconds. Release keys now. ESC cancels.\n",label[w],seconds);
    for(int i=0;i<20;i++) if(nextkey(100)==KEY_ESC){strcpy(message,"Cancelled.");return;}
    struct reading a=sample();
    if(!unplugged(a) || a.sec<=0 || a.count<0 || a.charge<=0 || a.bat<20) {
        strcpy(message,"Pre-check failed. Press Space to refresh.");return;
    }
    int timer=timerfd_create(CLOCK_BOOTTIME_ALARM,TFD_CLOEXEC|TFD_NONBLOCK);
    struct itimerspec its={.it_value={.tv_sec=seconds}};
    if(timer<0 || timerfd_settime(timer,0,&its,NULL)<0) {
        int err=errno;if(timer>=0) close(timer);
        snprintf(message,sizeof message,"Wake timer unavailable (errno %d). No suspend attempted.",err);return;
    }
    int err=trigger(w);
    close(timer);
    struct reading b=sample();
    bool same=readstr(CPU "online",restored,sizeof restored)>0 && !strcmp(initial,restored);
    bool ok=timed_ok(a,b,seconds,err)&&same;
    if(slot<2) {passed[w]=ok;if(!passed[0])passed[1]=false;}
    if(!same) passed[0]=passed[1]=false;
    char *row=rows[slot];
    if(!ok) {
        snprintf(row,sizeof rows[0],"CHECK  %lld s  result=%d  count %lld->%lld  CPUs %s",b.sec-a.sec,err,a.count,b.count,same?"OK":"CHECK");
        strcpy(message,"Early wake or error. Take a photo. Check the battery and wake key.");
    } else if(slot<2) {
        snprintf(row,sizeof rows[0],"PASS   %lld s    suspend count %lld -> %lld",b.sec-a.sec,a.count,b.count);
        strcpy(message,passed[1]?"Ready for 3 and 4. Use the same conditions for both.":"Wake confirmed. Next: 2 for 20 seconds.");
    } else if(comparable(a,b,seconds,err)) {
        long long avg=mean10(a,b);
        snprintf(row,sizeof rows[0],"OK   %lld s   %lld -> %lld uAh    %lld.%lld mA",b.sec-a.sec,a.charge,b.charge,avg/10,avg%10);
        strcpy(message,"Photograph this screen. Results are kept only in memory.");
    } else {
        snprintf(row,sizeof rows[0],"CHECK  %lld s   charge %lld -> %lld uAh",b.sec-a.sec,a.charge,b.charge);
        strcpy(message,"Power or gauge change. No average shown.");
    }
    if(a.boot>=0 && b.boot>=0 && a.mono>=0 && b.mono>=0) {
        size_t len=strlen(row);
        snprintf(row+len,sizeof rows[0]-len,"  clock gap %lld ms",(b.boot-a.boot)-(b.mono-a.mono));
    }
    usleep(600000);
    devices();  /* discard key events produced by waking */
}
int main(int argc,char **argv) {
    if(getpid()!=1) {
        if(argc!=2 || strcmp(argv[1],"--selftest")) return 64;
        int status=selftest();
        printf("RAMTEST calculation and rejection tests: %d\n",status);
        return status;
    }
    setvbuf(stdout,NULL,_IONBF,0);
    bool ok=!mount("devtmpfs","/dev","devtmpfs",MS_NOSUID,"mode=0755")
        && !mount("proc","/proc","proc",MS_NOSUID|MS_NODEV|MS_NOEXEC,NULL)
        && !mount("sysfs","/sys","sysfs",MS_NOSUID|MS_NODEV|MS_NOEXEC,NULL);
    char model[80];
    int test=selftest();
    if(!ok || test || readstr(DT "model",model,sizeof model)<=0 ||
       strcmp(model,"King Jim Pomera DM200") || access(DT "kingjim,ram-standby-test",F_OK) ||
       access("/sys/class/mmc_host",F_OK)==0 || access("/dev/mmcblk1",F_OK)==0) {
        if(access("/dev/ttyAMA0",F_OK)==0) console("/dev/ttyAMA0");
        printf("DM200 RAMTEST: mounts=%d selftest=%d; board or storage guard refused. No suspend.\n",ok,test);
        sleep(8);finish();
    }
    console("/dev/tty1");
    puts("DM200 RAMTEST 01 / Starting input and display...");
    for(int i=0;i<60;i++) {
        devices();
        if(nkeys>=2 && number(BAT "charge_now")>0 && number(RTC "since_epoch")>0 && !access("/dev/fb0",F_OK))break;
        usleep(250000);
    }
    devices();
    if(!nkeys || access("/dev/fb0",F_OK)!=0) {
        puts("Missing keyboard or display. Returning to normal boot.");
        sleep(6); finish();
    }
    show();
    long long last=msec(CLOCK_MONOTONIC);
    for(;;) {
        int k=nextkey(1000);
        if(msec(CLOCK_MONOTONIC)-last>600000) finish();
        if(!k) continue;
        if(k==KEY_R) finish();
        if(k>=KEY_1 && k<=KEY_4) run(k-KEY_1);
        else if(k!=KEY_SPACE) continue;
        last=msec(CLOCK_MONOTONIC);
        show();
    }
}
