// 서비스 이름을 정하는 곳. 화면의 이름은 여기 한 줄에서 바뀐다. 가로 로고(assets/logo.png)에는 이름이 그려져 있다.
export const NAME = "아차차";

document.title = NAME;
for (const el of document.querySelectorAll("[data-name]")) el.textContent = NAME;
document.getElementById("home").setAttribute("aria-label", `${NAME} 처음 화면으로`);
