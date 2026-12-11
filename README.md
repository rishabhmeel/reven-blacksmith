# This is an effort to generalise blacksmith to work on any ddr4 system


```bash
 
cd ~/blacksmith/reven
python3 src/mtx_gen.py --functions "7 14,15 18,16 19,17 20,8 9 12 13 18 19" --row 18-29
# these 4 bit functions got from re


python3 src/reven_patch.py --thresh 430
python3 src/reven_patch.py --write --thresh 430

```
use
```bash
bash thresh.sh
```
to get the thresh histogram values
things at the valley bottom is the thresh, the row buffer hit and conflict threshold, required to map out all the banks
 


```bash
mkdir build \ 
  && cd build \
  && cmake .. \
  && make -j$(nproc)


sudo ./blacksmith --dimm-id 1 --runtime-limit 21600 --ranks 1 --sweeping  
```



keep ranks 1, will generalise it to not ask for ranks anymore, as it was designed to be run only on single channel, like only one dimm installed which is single channel or dual channel




