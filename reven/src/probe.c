// Timing probe: measures access latency for random address pairs.
// Mirrors DramAnalyzer::measure_time but prints a histogram so we can
// see where the row-buffer-hit cluster ends and the conflict cluster begins.
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>

#define ROUNDS 1000
#define MEM_SIZE (1ULL << 30)   // 1 GB, same as the repo
#define SAMPLES 100000

static inline uint64_t rdtscp(void){ uint64_t lo,hi; asm volatile("rdtscp":"=a"(lo),"=d"(hi)::"rcx"); return (hi<<32)|lo; }
static inline void lfence(void){ asm volatile("lfence":::"memory"); }
static inline void mfence(void){ asm volatile("mfence":::"memory"); }
static inline void clflushopt(volatile void*p){ asm volatile("clflushopt (%0)"::"r"(p):"memory"); }

static int measure(volatile char*a1, volatile char*a2){
  uint64_t before=rdtscp(); lfence();
  for(int i=0;i<ROUNDS;i++){ (void)*a1;(void)*a2; clflushopt(a1);clflushopt(a2); mfence(); }
  uint64_t after=rdtscp();
  return (int)((after-before)/ROUNDS);
}

int main(void){
  // 1 GB huge page at a fixed address, like Memory::allocate_memory
  volatile char*mem = mmap((void*)0x2000000000ULL, MEM_SIZE, PROT_READ|PROT_WRITE,
      MAP_SHARED|MAP_ANONYMOUS|MAP_HUGETLB|(30UL<<26), -1, 0);  // 30<<26 = MAP_HUGE_1GB
  if(mem==MAP_FAILED){ perror("mmap 1G"); return 1; }
  memset((void*)mem,'A',MEM_SIZE);

  // histogram in 20-cycle buckets up to 2000
  int hist[101]={0}; int mn=1<<30,mx=0; long sum=0;
  srand(1234);
  for(int s=0;s<SAMPLES;s++){
    volatile char*a1 = mem + (((uint64_t)rand()*rand())%(MEM_SIZE/64))*64;
    volatile char*a2 = mem + (((uint64_t)rand()*rand())%(MEM_SIZE/64))*64;
    int t=measure(a1,a2);
    if(t<mn)mn=t; if(t>mx)mx=t; sum+=t;
    int b=t/20; if(b>100)b=100; hist[b]++;
  }
  printf("samples=%d  min=%d  max=%d  mean=%ld\n", SAMPLES, mn, mx, sum/SAMPLES);
  printf("cycles   count\n");
  for(int b=0;b<=100;b++) if(hist[b]) printf("%4d-%-4d %d\n", b*20, b*20+19, hist[b]);
  return 0;
}
