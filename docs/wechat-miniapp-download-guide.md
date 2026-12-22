# 微信小程序内下载 PDF 配置指南

本文档说明如何让"GK充电宝对话PDF输出"页面中的**小程序内下载**按钮在微信小程序中正常工作。

---

## 一、实现原理

1. 对话导出页面（`https://paper-lib.huamedicine.com/chat-exports/{id}.html`）内嵌在微信小程序的 `web-view` 中。
2. 页面检测到当前环境是微信小程序后，会显示**小程序内下载**按钮。
3. 用户点击按钮，页面通过 `wx.miniProgram.navigateTo` 跳转到小程序原生页面：
   ```
   /pages/download/download?url=<PDF完整URL>&filename=<文件名.pdf>
   ```
4. 小程序原生页面调用 `wx.downloadFile` 下载 PDF，然后使用 `wx.openDocument` 打开预览。

---

## 二、后端代码变更

`backend.py` 中的导出页面已更新：

- 按钮默认仍然隐藏（在普通浏览器中不显示）。
- 当页面运行在小程序 `web-view` 中时，自动显示按钮。

确保远程后端（`10.8.8.28`）已拉取最新代码并重启。

---

## 三、小程序端配置

### 1. 添加下载页面

在小程序项目中创建以下文件：

#### `pages/download/download.wxml`

```xml
<view class="container">
  <text class="title">PDF 下载</text>
  <text class="filename">{{filename}}</text>

  <button wx:if="{{!downloading && !saved}}" type="primary" bindtap="downloadFile">
    下载 PDF
  </button>

  <view wx:if="{{downloading}}">
    <progress percent="{{progress}}" show-info />
    <text>下载中...</text>
  </view>

  <button wx:if="{{saved}}" type="default" bindtap="openFile">
    打开预览
  </button>

  <text class="tips" wx:if="{{errorMsg}}">{{errorMsg}}</text>
</view>
```

#### `pages/download/download.js`

```javascript
Page({
  data: {
    url: '',
    filename: '',
    downloading: false,
    progress: 0,
    saved: false,
    filePath: '',
    errorMsg: ''
  },

  onLoad(options) {
    if (!options.url) {
      this.setData({ errorMsg: '缺少下载地址' });
      return;
    }
    this.setData({
      url: decodeURIComponent(options.url),
      filename: decodeURIComponent(options.filename || 'document.pdf')
    });
  },

  downloadFile() {
    const { url } = this.data;
    this.setData({ downloading: true, progress: 0, errorMsg: '' });

    const downloadTask = wx.downloadFile({
      url,
      success: (res) => {
        if (res.statusCode === 200) {
          this.setData({
            filePath: res.tempFilePath,
            saved: true,
            downloading: false
          });
          wx.showToast({ title: '下载完成', icon: 'success' });
        } else {
          this.setData({
            downloading: false,
            errorMsg: `下载失败：HTTP ${res.statusCode}`
          });
        }
      },
      fail: (err) => {
        this.setData({
          downloading: false,
          errorMsg: `下载失败：${err.errMsg}`
        });
      }
    });

    downloadTask.onProgressUpdate((res) => {
      this.setData({ progress: res.progress });
    });
  },

  openFile() {
    const { filePath } = this.data;
    wx.openDocument({
      filePath,
      showMenu: true,
      success: () => console.log('打开成功'),
      fail: (err) => wx.showToast({ title: err.errMsg, icon: 'none' })
    });
  }
});
```

#### `pages/download/download.json`

```json
{
  "usingComponents": {}
}
```

#### `pages/download/download.wxss`

```css
.container {
  padding: 40rpx;
  display: flex;
  flex-direction: column;
  align-items: center;
}
.title {
  font-size: 40rpx;
  font-weight: bold;
  margin-bottom: 20rpx;
}
.filename {
  font-size: 28rpx;
  color: #666;
  margin-bottom: 60rpx;
  text-align: center;
  word-break: break-all;
}
button {
  width: 80%;
  margin: 20rpx 0;
}
.tips {
  color: #999;
  font-size: 26rpx;
  margin-top: 40rpx;
  text-align: center;
}
```

---

### 2. 在 `app.json` 中注册页面

```json
{
  "pages": [
    "pages/index/index",
    "...",
    "pages/download/download"
  ]
}
```

---

### 3. 配置业务域名白名单

在微信小程序后台（mp.weixin.qq.com）中：

1. 进入 **开发管理 → 开发设置 → 服务器域名**。
2. 在 **downloadFile 合法域名** 中添加：
   ```
   https://paper-lib.huamedicine.com
   ```
3. 在 **webview 域名** 中也添加：
   ```
   https://paper-lib.huamedicine.com
   ```
4. 保存后，重新编译小程序并刷新开发者工具缓存。

> 注意：小程序只信任 HTTPS 域名，且不能使用 IP 地址。

---

### 4. web-view 中加载导出页面

在小程序中，使用 `web-view` 组件加载对话导出链接：

```xml
<web-view src="https://paper-lib.huamedicine.com/chat-exports/{export_id}.html"></web-view>
```

---

## 四、用户操作流程

1. 用户在小程序中打开导出的 HTML 页面。
2. 页面顶部显示 **小程序内下载** 按钮（仅在小程序环境中显示）。
3. 用户点击按钮，小程序跳转到 `/pages/download/download`。
4. 页面显示文件名，用户点击 **下载 PDF**。
5. 下载完成后，用户点击 **打开预览** 查看 PDF。

---

## 五、常见问题排查

| 问题 | 可能原因 | 解决方案 |
|---|---|---|
| 按钮不显示 | 页面未在小程序 web-view 中打开 | 确保通过小程序 `web-view` 打开，而不是直接在微信内置浏览器中打开 |
| 点击按钮无反应 | 缺少 `pages/download/download` 页面 | 检查页面路径是否正确，并已注册到 `app.json` |
| 下载失败 | 域名未加入白名单 | 在小程序后台添加 `https://paper-lib.huamedicine.com` 到 downloadFile 合法域名 |
| 下载成功但无法打开 | PDF 文件损坏或路径错误 | 检查 `url` 参数是否为完整的 `https://paper-lib.huamedicine.com/chat-exports/{id}.pdf` |
| 普通浏览器中按钮也显示 | 后端代码未更新 | 确保远程后端已拉取最新代码并重启 |

---

## 六、后端重启命令

在远程后端服务器（`10.8.8.28`）上执行：

```bash
cd /path/to/paper-lib
git pull origin master
pm2 restart paper-lib-backend
pm2 save
```

---

## 七、接口信息汇总

| 接口 | 方法 | 说明 |
|---|---|---|
| `https://paper-lib.huamedicine.com/api/export-chat` | POST | 提交 Markdown，返回导出 HTML 链接 |
| `https://paper-lib.huamedicine.com/chat-exports/{id}.html` | GET | 导出的对话 HTML 页面 |
| `https://paper-lib.huamedicine.com/chat-exports/{id}.pdf` | GET | 对应的 PDF 文件下载地址 |

---

*文档生成时间：2026-09-03*
