window.smartprocess_navatel = window.smartprocess_navatel || {};
window.smartprocess_navatel.phone = {
	state() {
		return {
			registered: false,
			in_call: false,
			reason: "ثبت WebRTC تا وارد شدن آدرس WebSocket و اطلاعات SIP انجام نمی‌شود.",
		};
	},
};
