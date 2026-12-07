import { createApp } from "vue";
import App from "./App.vue";
import { installOriginTracking } from "./composables/useOrigin";
import { installSpotlight } from "./composables/useSpotlight";
import { slideIndicator } from "./directives/slideIndicator";
import { scramble } from "./directives/scramble";
// 仪表读数用的窄体与等宽字体随包打进来（OFL-1.1），离线部署也不缺字形；只取用得到的字重与拉丁子集。
import "@fontsource/barlow-condensed/latin-500.css";
import "@fontsource/barlow-condensed/latin-600.css";
import "@fontsource/barlow-condensed/latin-700.css";
import "@fontsource/ibm-plex-mono/latin-400.css";
import "@fontsource/ibm-plex-mono/latin-500.css";
import "./styles.css";

installOriginTracking();
// 面板上跟着指针走的淡光：整页一个监听，见 useSpotlight。
installSpotlight();

const app = createApp(App);
// 滑动指示器全局注册：导航下划线、时段选中框、各端概况选中框用它。
// 分段开关与列表选中态不用它——底色滑过文字会把反色的字拖成看不清。
app.directive("slide-indicator", slideIndicator);
// 解码式文字入场：品牌名、页面标题、仪表读数的标签用它。
app.directive("scramble", scramble);
app.mount("#app");
