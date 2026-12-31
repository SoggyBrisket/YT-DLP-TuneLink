# Play services' messages are read and written by the names and annotations of microG's fields.
-keep class com.google.android.gms.** { *; }
-keep class org.microg.** { *; }
-keepattributes RuntimeVisibleAnnotations,Signature,InnerClasses,EnclosingMethod
-dontwarn com.google.android.gms.**
-dontwarn org.microg.**

# The code is public, and errors stay readable.
-dontobfuscate
