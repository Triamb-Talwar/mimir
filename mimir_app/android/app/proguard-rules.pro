# Vosk speech recognition uses JNA (Java Native Access). R8 must NOT rename or
# strip JNA or Vosk classes, or the native library fails to bind its fields
# (UnsatisfiedLinkError: Can't obtain peer field ID for com.sun.jna.Pointer).
-keep class com.sun.jna.** { *; }
-keep class * implements com.sun.jna.** { *; }
-keepclassmembers class com.sun.jna.** { *; }
-keep class org.vosk.** { *; }
-dontwarn com.sun.jna.**
-dontwarn java.awt.**
