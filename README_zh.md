[EN](https://github.com/HuJK/Code-Server-Hub/blob/master/README.md) | [中文](https://github.com/HuJK/Code-Server-Hub/blob/master/README_zh.md)

# Code-Server-Hub
這個專案最初是想要類似jupyter hub一樣，直接在網頁登入jupyterlab，而不用每個人ssh進去開server
不過我開的是code-server，僅此而已

但是後來覺得好用，我又是學校lab的網管，我就幫lab的伺服器寫了一個一鍵安裝腳本。沒想到挺方便的，功能越加越多了

# 這個專案是什麼?
[https://github.com/HuJK/Code-Server-Hub/blob/master/util/sites/README_zh.md](https://github.com/HuJK/Code-Server-Hub/blob/master/util/sites/README_zh.md)

## 如何運作的
這是一個nginx設定檔，會拿你的登入資訊和limux pam模組去認證，認證通過以後以你的身分跑一個code-server(普通版)或是docker container，裡面有code-server(docker版)

# 安裝教學

## 腳本安裝

其實這已經不是單純的安裝腳本了，這是我們實驗室訓練server的一鍵配置腳本了。適用 Ubuntu 18.04/20.04，其他的應該也能用，我沒試過

安裝前請先手動安裝nvidia-driver，並保證```nvidia-smi```不報錯。要一鍵自動安裝nvidia驅動幾乎不可能...麻煩先手動安裝好驅動，再執行本腳本了

### 交互安裝。安裝過程一步步問你yes/no
```
wget https://raw.githubusercontent.com/HuJK/Code-Server-Hub/master/install.sh
chmod 755 install.sh 
sudo install.sh
```

### 這個是給我們lab server用的安裝腳本，全部啟用
```
wget https://raw.githubusercontent.com/HuJK/Code-Server-Hub/master/install.sh
chmod 755 install.sh 
sudo ./install.sh -hp=yes -hps=yes -pq=yes -st=yes -jph=yes -pip3=yes -c=yes -d=yes -de=yes -dn=yes -dp=yes
```

### 參數說明:

|  參數   | 說明  | 佔用端口|
|  ----  | ----  | --- |
|     | 專案本體 |8443|
| hp  | 替換掉nginx預設首頁 |80|
| hps | 幫首頁啟用https             |443|
| pq  | 安裝pwquality，強迫server底下所有人只能用強密碼<br/>預設要求:大小寫+數字符號各1，長度>=8，不能包含username，啟用字典檢查 ||
| st  | 安裝 [servstat後端](https://github.com/HuJK/servstat)<br />這是朋友寫的一個探針，用來方便lab同學查詢顯卡使用狀況，是誰在用              |9989|
| jph | 安裝jupyterhub，ML server必備|18517,8001|
| pip3| 安裝python3-pip。已安裝會跳過 ||
| c   | 安裝[cockpit](https://github.com/cockpit-project/cockpit)                  |9090|
| d   | 安裝docker版code-server-hub。使用```-d=podman```可改用rootful podman當容器引擎，選擇的引擎會記錄在```/etc/code-server-hub/config.json```  |2087|
| de  | 安裝容器引擎(docker，若```-d=podman```則安裝podman)，已安裝會跳過 ||
| dn  | 安裝nvidia容器支援(docker和podman都走CDI)，已安裝會跳過 ||
| di  | 沒有GPU的主機要用的image，例如```-di=minimal```，存在```config.json```的```image.cpu```。預設：沿用已設定的值，全新安裝為```standard``` ||
| dp  | 安裝portainer，已安裝會跳過     |9000|

#### 容器引擎設定檔: config.json
安裝腳本會產生```/etc/code-server-hub/config.json```(本機設定，不在git追蹤內，重跑安裝也不會覆蓋)記錄使用哪個容器引擎與image：
```json
{
  "engine": "podman",
  "image": { "cpu": "standard", "gpu": null },
  "idmap": {
    "enable": true,
    "size": 1000000000,
    "offset": 1000000000,
    "passthrough_ranges": [[10000, 99999], [100000000, 999999999]]
  }
}
```
* ```engine```: ```docker``` 或 ```podman```(rootful)。所有工具腳本(```util/engine.sh```、```util/create_docker.py```等)都會讀這個檔案決定要呼叫哪個引擎。檔案不存在時預設為```docker```。
* ```image```: 使用者容器的image。容器無法使用GPU時用```cpu```，可以時用```gpu```。值含```/```或```:```視為完整image名稱(例如```myrepo/myimage:1.0```)，否則視為```whojk/code-server-hub-docker```的tag。沒設或```null```：由```Dockerfile/versions.json```決定，GPU主機挑符合CUDA版本的```basicML```，否則```minimal```。不要直接改```Dockerfile/versions.json```：它在git追蹤內，本地修改會讓```upgrade.sh```的```git pull```失敗(```upgrade.sh```會把這種修改搬進```config.json```)。
* podman模式需要 **podman >= 5.0**：舊版對多段uidmap無法使用idmapped mount，會為每個使用者把整個image複製+chown一份(首次啟動極慢+磁碟重複佔用)。當機器上沒有podman或版本太舊時，若apt提供的podman >= 5(Ubuntu 25.04以後)，```install.sh```會直接用apt安裝；否則(例如Ubuntu 24.04只有4.9)會安裝釘選版本的[podman-static](https://github.com/mgoltzsche/podman-static) release(自帶crun/conmon/netavark)到```/usr/local```，並建立```podman.socket``` systemd unit。版本釘在```install.sh```開頭的```PODMAN_STATIC_VERSION```變數，apt和```upgrade.sh```都不會更新它。
* ```seccomp```: 使用者容器的seccomp設定檔，兩種引擎都適用。```"default"```(或沒設)：```util/seccomp.json```，即docker的預設設定再允許```personality(ADDR_NO_RANDOMIZE)```，讓debugger可以關閉ASLR；搭配```--cap-add=SYS_PTRACE```，gdb可以attach與逐步執行。建立namespace(巢狀user namespace)、```mount```、```bpf```、```perf_event_open```等需要```CAP_SYS_ADMIN```的系統呼叫仍然被擋，每台主機都一樣，不受```kernel.apparmor_restrict_unprivileged_userns```影響。```"unconfined"```關閉seccomp，絕對路徑則改用其他設定檔。只影響之後建立的容器。
* ```idmap```: 只有podman模式使用。每個容器會帶上```--uidmap```/```--gidmap```，只有該使用者自己持有、且落在```passthrough_ranges```內的UID/GID會identity map進容器；其餘所有ID(包含容器內root)都會+```offset```映射到host上沒有任何真實帳號的高號段。因此就算在容器內提權到root，也無法存取```/data```等共用掛載上其他使用者的檔案。設```"enable": false```可停用。映射在容器建立時就固定了，所以另有一個precreate hook(```util/podman_idmap_hook.py```，安裝在```/usr/share/containers/oci/hooks.d/```)在每次容器啟動時依使用者當下的host群組重建gid map：加入或退出群組，下次重啟容器就生效，不用重建。

#### 安全性: docker模式 vs podman模式
**多人使用請用podman模式(並開啟```idmap```)。docker模式只適合單人或完全信任的使用者。**

* **docker模式：容器內的root就是host的root(uid 0)。** 它保有```CAP_DAC_OVERRIDE```/```CAP_FOWNER```，所以會無視所有bind mount(```/data```、家目錄)上的POSIX權限與ACL；又有```CAP_SETUID```可以切成任何uid，ACL授權給「alice」時，無法分辨是alice本人還是root假扮的alice。拿掉這些capability的話，容器內也無法安裝套件。它寫到共享儲存上的檔案，擁有者和權限都由它決定：例如在家目錄放一個setuid-root執行檔，任何人在host上執行就拿到**host root**。```userns-remap```也沒用：它是整個daemon共用一組對應，無法把每個使用者自己的uid原樣對應進去。
* ACL解決不了這個問題。SELinux(MCS類別)可以關住容器root，但在Ubuntu上不實際，權限單位是類別而不是uid，所有檔案都要重新標記。AppArmor可以限制容器root能碰的路徑，但在允許的路徑內root仍然什麼都能做。
* 如果還是要用docker模式：在**host**上把```/home```和其他共享目錄掛成```nosuid,nodev```(```install.sh```對```/data/local```已經這樣做)，這才是擋住上述host提權的關鍵。CDI掛載在容器內也會加上```nosuid,nodev```，但那只會讓容器*內*的setuid檔和裝置節點失效，擋不住容器root建立它們拿去host上用。非CDI的備援路徑(```--mount```)無法設定這兩個選項。
* **podman模式：** 每個容器有自己的user namespace，只有該使用者自己的uid/gid會identity map進去(見上面的```idmap```)。容器root在host上是沒有任何帳號的無權限uid，所以host核心對共享儲存照常執行POSIX權限和ACL，連容器root也繞不過；它建立的setuid檔也只會setuid成那個無權限uid。容器內的root仍然可以在自己的image裡隨意安裝。

#### 每個使用者的GPU與掛載: conf_gpu.py / conf_storage.py
每個使用者的容器能用哪些GPU、掛哪些host目錄屬於各站自己的政策，所以放在git追蹤之外，是兩個可選的Python檔，以root執行：

| 檔案(從哪複製) | 函式 | 回傳 |
|---|---|---|
| ```/etc/code-server-hub/conf_gpu.py```(```example.conf_gpu.py```) | ```get_gpus(user)```<br>可選：```watch_gpus(hub)```、```restart_policy(change)```、```notify_user(name, text)``` | ```"all"```或GPU編號/UUID的list(```[]```=不給GPU)。可選函數見[GPU分配推送](#gpu分配推送-cshub-policy-watch) |
| ```/etc/code-server-hub/conf_storage.py```(```example.conf_storage.py```) | ```get_mounts(user)``` | ```{"rw": [...], "ro": [...], "rro": [...]}```，每項為```"/path"```或```("/host", "/容器內路徑")``` |

```user```有```.name .uid .gid .gids .groups .home .hostname .mirror_gpus```。因為是一般Python，可以依群組判斷、呼叫外部排程API等(見範例檔)。
```python
def get_gpus(user):
    if user.name == "hujk":
        return "all"
    if "cpuonly" in user.groups:
        return []
    return [0, 1, 2, 3, 5, 6, 7]
```
* ```rw```：可讀寫。```ro```：唯讀，但底下的子掛載維持各自權限(```/data```唯讀、```/data/local```可寫)。```rro```：整棵樹唯讀。host上不存在的路徑會跳過並警告。```/etc/localtime```、sock資料夾、envs檔一定會掛載。
* 檔案不存在=預設值：全部GPU；```rw``` ```/data/local```+家目錄、```ro``` ```/data```。舊的```util/gpuuser.json```/```util/storageuser.json```仍會被預設值讀取。
* 檔案(以及```/etc/code-server-hub```)必須是root擁有且group/other不可寫，否則拒絕載入。函式丟出例外時容器不會啟動。

**不重建image、不重啟daemon就能生效。** 每個容器建立時只帶一個固定的per-user [CDI](https://github.com/cncf-tags/container-device-interface)裝置名稱```--device code-server-hub.local/user=<使用者名稱>```。```util/user_cdi.py```會產生```/etc/cdi/code-server-hub.json```把這個名稱展開成該使用者的GPU和bind mount，docker和podman都在**每次容器啟動時**才解析CDI名稱。使用者每次透過hub啟動容器時都會重新eval政策；要讓執行中的容器套用變更：
```bash
sudo python3 /etc/code-server-hub/util/user_cdi.py apply   # 重新eval所有人，依restart_policy()重啟正在執行的容器
sudo python3 /etc/code-server-hub/util/user_cdi.py apply --user alice   # 只處理alice
sudo python3 /etc/code-server-hub/util/user_cdi.py show    # 查看每個使用者目前的GPU與掛載
```
預設在GPU或掛載被拿走時重啟容器；只有增加時等容器下次啟動才生效(見下方```restart_policy```)。其他使用者完全不受影響。```apply --no-restart```只更新spec，等容器下次啟動才生效。升級驅動或增減GPU後加上```--refresh```(```initgpu.service```開機時也會自動做)。```apply```時某個使用者的政策丟例外，該使用者維持上一次的分配。
* podman模式：NVIDIA的CDI hook(```nvidia-cdi-hook```)在容器的user namespace裡讀不到OCI bundle而無法執行，所以```user_cdi.py```會改由```util/cdi_userns_hook.py```用```nsenter```進入容器的user + mount namespace執行，權限仍只有容器內的root。
* 需要podman >= 5，或docker >= 25且開啟CDI(新版預設開啟；```install.sh```會在```daemon.json```設定```"features": {"cdi": true}```)。不符合時GPU與掛載在建立容器時就固定。
* ```docker inspect```看不到CDI加的掛載，請用```user_cdi.py show```。
* 自己放進```/etc/cdi```、```/var/run/cdi```的檔案要小心：dockerd每次變動都會重新讀取這些目錄，而CDI解析器有些bug會讓**整個daemon直接panic**，而不是拒絕該spec(docker 29.x遇到單一字元的vendor或class名稱，例如```example.com/m```，就會panic)。放進去之前先驗證，用原子寫入(先寫檔名不是```.json```/```.yaml```結尾的暫存檔再```mv```)，```user_cdi.py```就是這樣做；並在```daemon.json```開```"live-restore": true```，讓dockerd掛掉時容器繼續執行。
* 此功能之前建立的容器會維持原本固定的GPU與掛載(```user_cdi.py show```會標示```legacy```)，需要用```util/delete_docker.py```重建一次。
* 執行中的容器無法熱插拔GPU或掛載，必須重啟容器。

#### GPU分配推送: cshub-policy-watch
帳號系統修改某個使用者的GPU時，服務```cshub-policy-watch```(```util/policy_watch.py```，由```install.sh```安裝)會立刻套用：

1. 在背景執行```conf_gpu.py```的```watch_gpus(hub)```。這個函數從帳號系統接收本機的GPU分配，用```hub.snapshot({user: gpus, ...}, version)```/```hub.update(user, gpus, version)```交給服務。分配會存在```/var/lib/code-server-hub/gpu-mirror.json```，```get_gpus(user)```裡可以用```user.mirror_gpus```讀到，登入時也一樣。函數丟例外或結束時會以退避方式重新執行；```conf_gpu.py```被修改時會設定```hub.stopping```，請盡快結束。
2. 有變動的使用者會重新eval(2秒去抖動)，對每個執行中的容器由```restart_policy(change)```決定：```None```=不重啟(下次啟動才生效)、```0```=立刻重啟、```N```=N秒後重啟。寬限期間分配又恢復的話會取消重啟；期間使用者自己重啟過容器的話就不再重啟。每個步驟都會呼叫```notify_user(name, text)```(預設只記log)。
3. 每10分鐘仍會重新eval所有人，所以漏掉的推送(主機關機、連線中斷)最後還是會套用。沒有定義```watch_gpus```時只會做這個定時對帳。
4. 群組成員也算(podman且開啟```idmap```)：容器對應的是啟動時使用者所在的群組(由precreate hook ```util/podman_idmap_hook.py```決定)，所以被移出或加入群組要重啟才生效。服務每2秒看一次```/etc/group```與```/etc/passwd```，變了(例如帳號系統同步過來)就重新eval所有人。只算```passthrough_ranges```內、容器真的會對應的群組。

```change```有```.user .old_gpus .new_gpus .removed .added .old_mounts .new_mounts .mounts_removed .mounts_added .gids_removed .gids_added```。預設政策：GPU、掛載或群組被拿走時立刻重啟，只有增加時不重啟：
```python
def restart_policy(change):
    if change.gids_removed:
        return 0          # 被移出群組：不能再碰到該群組的檔案
    if change.removed or change.mounts_removed:
        return 300        # 給5分鐘存checkpoint
    return None           # 「有變動就重啟」：return 0 if change.added else None
```
日誌：```journalctl -u cshub-policy-watch -f```。

**```example.conf_gpu.py```使用的協定**(HTTP long-poll，只用Python標準函式庫)。主機只用hostname表明身份：帳號系統只提供資訊。**請用https提供服務**：從它來的分配會被直接採用，假冒的伺服器就能發放GPU。

| 請求 | 回應 |
|---|---|
| ```GET /gpus?host=<hostname>&user=<name>``` | ```{"gpus": [0, 1]}```：單一使用者，鏡像裡還沒有該使用者時使用 |
| ```GET /gpus?host=<hostname>&wait=50```(沒有```since```，或伺服器無法提供該```since```之後的變動) | 快照，立即回應：```{"version": 120, "users": {"alice": [0, 1], "bob": []}}``` |
| ```GET /gpus?host=<hostname>&since=120&wait=50``` | version 120之後一有變動就回```{"version": 121, "changes": {"alice": [0]}}```；```wait```秒內沒變動則回```{"version": 120, "changes": {}}``` |

* ```gpus```：```"all"```，或**本機**的GPU編號/UUID list(```[]```=不給GPU)。```changes```裡的```null```代表把該使用者從鏡像移除。
* ```version```：每次變動遞增。比已知版本舊的update會被忽略；快照一律接受，所以伺服器重啟、計數器歸零也沒問題。
* 快照裡沒有的使用者會從鏡像移除，之後```get_gpus```會改用```&user=```查詢。
* 換成其他傳輸方式(WebSocket、SSE、message queue)也一樣，只要改```watch_gpus```。

### 如果想要安裝在自己VPS用，我推薦的安裝參數
#### 最小安裝
```
sudo ./install.sh -hp=no -hps=no -pq=no -st=no -jph=no -pip3=no -c=no -d=no -de=no -dn=no -dp=no
```

Demo:
[https://cshub.hujk.org/200-panel.html](https://cshub.hujk.org/200-panel.html) 

user|passwd
----|---------------
root|DockerAtHeroku

#### 一個人用的server，安裝普通版
```
sudo ./install.sh -hp=no -hps=no -pq=no -st=no -jph=yes -pip3=yes -c=yes -d=no -de=no -dn=no -dp=no
```

#### 多個人用的server，安裝普通版+docker版+pwquality
```
sudo ./install.sh -hp=no -hps=no -pq=yes -st=no -jph=yes -pip3=yes -c=yes -d=yes -de=yes -dn=yes -dp=yes
```

然後用瀏覽器訪問server ip即可

## 手動安裝(請手動搞定依賴)
依賴:

* 有lua和auth-pam模組的nginx
* wget curl
* openssl
* git
* python3 python3-pip
* p7zip

偵測CPU架構的bash函數
```
function get_cpu_architecture()
{
    local cpuarch;
    cpuarch=$(uname -m)
    case $cpuarch in
         x86_64)
              echo "amd64";
              ;;
         aarch64)
              echo "arm64";
              ;;
         *)
              echo "Not supported cpu architecture: ${cpuarch}"  >&2
              exit 1
              ;;
    esac
}
cpu_arch=$(get_cpu_architecture)

if [ -f /etc/os-release ]; then
    . /etc/os-release
fi
```

下載本專案
```
cd /etc
git clone --depth 1 https://github.com/HuJK/Code-Server-Hub.git code-server-hub
cd /etc/code-server-hub
```

設定權限，允許nginx讀寫必要檔案+使用pam_module認證
```
usermod -aG shadow www-data
echo "###set permission###"
mkdir -p /etc/code-server-hub/.cshub
mkdir -p /etc/code-server-hub/envs
chmod -R 755 /etc/code-server-hub/.cshub
chmod -R 775 /etc/code-server-hub/util
chmod -R 773 /etc/code-server-hub/sock
chmod -R 770 /etc/code-server-hub/envs
chmod -R 700 /etc/code-server-hub/cert
chgrp shadow /etc/code-server-hub/envs
chgrp shadow /etc/code-server-hub/util/anime_pic
```

自簽名證書
```
echo "###generate self signed cert###"
echo "###You should buy or get a valid ssl certs           ###"
echo "###Now I generate a self singed certs in cert folder ###"
echo "###But you should replace it with valid a ssl certs  ###"
echo '###Remember update your cert for cockpit too!        ###'
echo '### cat ssl.pem ssl.key > /etc/cockpit/ws-certs.d/0-self-signed.cert###'
cd /etc/code-server-hub/cert
openssl genrsa -out ssl.key 2048
openssl req -new -x509 -key ssl.key -out ssl.pem -days 3650 -subj /CN=localhost
```

### 安裝普通版
依賴:
* tmux
* npm

下載最新的 code-server
```
cd /etc/code-server-hub
curl -L -s https://api.github.com/repos/cdr/code-server/releases/latest \
| grep "browser_download_url.*linux-${cpu_arch}.tar.gz" \
| cut -d : -f 2,3 \
| tr -d \" \
| wget -i - -O code-server.tar.gz
echo "###unzip code-server.tar.gz###"

rm -r /etc/code-server-hub/.cshub/* || true
tar xzvf code-server.tar.gz -C .cshub
mv .cshub/*/* .cshub/
rm code-server.tar.gz
```

把設定檔軟連結去nginx
```
cd /etc/code-server-hub
ln -s /etc/code-server-hub/code            /etc/nginx/sites-available/code
ln -s ../sites-available/code              /etc/nginx/sites-enabled/code
```

瀏覽器訪問 ```https://[your_ip]:8443```

### 安裝Docker版
依賴:
* docker
* nvidia-docker(可選)


以下鏡像三選一

|  鏡像   |  說明 |
|  ----  | ----  | 
|  ```docker pull whojk/code-server-hub-docker:minimal```   | CPU | 
|  ```docker pull whojk/code-server-hub-docker:standard```  | CPU | 
|  ```docker pull whojk/code-server-hub-docker:basicML```   | GPU | 
 
自己build請參考[https://github.com/HuJK/Code-Server-Hub/tree/master/Dockerfile](https://github.com/HuJK/Code-Server-Hub/tree/master/Dockerfile)

然後在```/etc/code-server-hub/config.json```設定，見[容器引擎設定檔](#容器引擎設定檔-configjson)的```image```：
```json
"image": { "cpu": "whojk/code-server-hub-docker:minimal", "gpu": "myrepo/my-ml-image:1.0" }
```

把設定檔軟連結去nginx
```
cd /etc/code-server-hub
ln -s /etc/code-server-hub/code-hub-docker /etc/nginx/sites-available/code-hub-docker
ln -s ../sites-available/code-hub-docker   /etc/nginx/sites-enabled/code-hub-docker
```

瀏覽器訪問 ```https://[your_ip]:2087```

